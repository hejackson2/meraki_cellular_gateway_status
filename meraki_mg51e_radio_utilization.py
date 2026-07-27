#!/usr/bin/env python3
"""
Query Meraki MG51E cellular gateway radio/uplink utilization across all networks in an organization.

This script uses the Meraki Dashboard API to inventory MG cellular gateways and export:
- Uplink/radio status: provider, signal type, connection type, RSRP, RSRQ, ICCID, IPs
- Current SIM data usage by slot
- Optional historical cellular data usage by interval
- Optional latest tower/cell information

Note: The Meraki API does not currently expose a cellular "radio utilization percentage" for MGs
like Wi-Fi channel utilization. This script treats cellular data usage plus radio status/signal
metrics as the available utilization telemetry.

Required environment variable:
  MERAKI_DASHBOARD_API_KEY

Examples:
  python3 meraki_mg51e_radio_utilization.py --org-id 123456 --output mg51e_radio_utilization.csv
  python3 meraki_mg51e_radio_utilization.py --org-id 123456 --timespan 86400 --interval 300 --json mg51e.json
  python3 meraki_mg51e_radio_utilization.py --org-id 123456 --models MG51E MG51 --no-history
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE_URL = "https://api.meraki.com/api/v1"
API_KEY_ENV = "MERAKI_DASHBOARD_API_KEY"


class MerakiAPIError(RuntimeError):
    pass


class SimpleResponse:
    def __init__(self, url: str, status_code: int, headers: Dict[str, str], text: str):
        self.url = url
        self.status_code = status_code
        self.headers = headers
        self.text = text

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> Any:
        return json.loads(self.text)


class MerakiClient:
    def __init__(self, api_key: str, base_url: str = BASE_URL, timeout: int = 60, max_retries: int = 5):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.headers = {
            "X-Cisco-Meraki-API-Key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "mg51e-radio-utilization-script/1.0",
        }

    def get(self, path_or_url: str, params: Optional[List[Tuple[str, Any]]] = None) -> Tuple[Any, SimpleResponse]:
        url = path_or_url if path_or_url.startswith("http") else f"{self.base_url}/{path_or_url.lstrip('/')}"
        if params:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{urlencode(params, doseq=True)}"

        for attempt in range(self.max_retries + 1):
            request = Request(url, headers=self.headers, method="GET")
            try:
                with urlopen(request, timeout=self.timeout) as raw_response:
                    text = raw_response.read().decode("utf-8")
                    response = SimpleResponse(
                        url=raw_response.geturl(),
                        status_code=raw_response.status,
                        headers=dict(raw_response.headers.items()),
                        text=text,
                    )
            except HTTPError as exc:
                text = exc.read().decode("utf-8", errors="replace")
                response = SimpleResponse(
                    url=url,
                    status_code=exc.code,
                    headers=dict(exc.headers.items()) if exc.headers else {},
                    text=text,
                )
            except URLError as exc:
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 30))
                    continue
                raise MerakiAPIError(f"GET {url} failed: {exc}") from exc

            if response.status_code == 429:
                retry_after = int(float(response.headers.get("Retry-After", "1")))
                time.sleep(retry_after + 0.25)
                continue

            if 500 <= response.status_code < 600 and attempt < self.max_retries:
                time.sleep(min(2 ** attempt, 30))
                continue

            if not response.ok:
                raise MerakiAPIError(f"GET {response.url} failed: HTTP {response.status_code}: {response.text[:1000]}")

            return (response.json() if response.text.strip() else None), response

        raise MerakiAPIError(f"GET {url} failed after {self.max_retries} retries")

    def get_all_pages(self, path: str, params: Optional[List[Tuple[str, Any]]] = None) -> Any:
        all_items: List[Any] = []
        first_payload: Optional[Any] = None
        next_url: Optional[str] = None
        first = True

        while True:
            payload, response = self.get(next_url or path, params=params if first else None)
            first = False

            if first_payload is None:
                first_payload = payload

            if isinstance(payload, dict) and isinstance(payload.get("items"), list):
                all_items.extend(payload["items"])
            elif isinstance(payload, list):
                all_items.extend(payload)
            else:
                return payload

            next_url = parse_next_link(response.headers.get("Link"))
            if not next_url:
                break

        if isinstance(first_payload, dict) and "items" in first_payload:
            result = dict(first_payload)
            result["items"] = all_items
            return result
        return all_items


def parse_next_link(link_header: Optional[str]) -> Optional[str]:
    if not link_header:
        return None
    for part in link_header.split(","):
        sections = part.strip().split(";")
        if len(sections) < 2:
            continue
        url_part = sections[0].strip()
        rel_parts = [s.strip() for s in sections[1:]]
        if any(s == 'rel="next"' for s in rel_parts):
            if url_part.startswith("<") and url_part.endswith(">"):
                return url_part[1:-1]
    return None


def chunks(values: List[str], size: int) -> Iterable[List[str]]:
    for i in range(0, len(values), size):
        yield values[i:i + size]


def array_params(name: str, values: Iterable[str]) -> List[Tuple[str, str]]:
    # Meraki Dashboard API array query parameters are encoded with [] suffix,
    # e.g. serials[]=Qxxx-xxxx-xxxx&serials[]=Qyyy-yyyy-yyyy.
    return [(f"{name}[]", value) for value in values]


def get_network_map(client: MerakiClient, org_id: str) -> Dict[str, Dict[str, Any]]:
    networks = client.get_all_pages(f"/organizations/{org_id}/networks", params=[("perPage", 1000)])
    return {n.get("id"): n for n in networks if n.get("id")}


def get_mg_uplink_statuses(client: MerakiClient, org_id: str, models: List[str]) -> List[Dict[str, Any]]:
    statuses = client.get_all_pages(f"/organizations/{org_id}/cellularGateway/uplink/statuses", params=[("perPage", 1000)])
    wanted = {m.upper() for m in models}
    return [s for s in statuses if str(s.get("model", "")).upper() in wanted]


def get_current_usage(client: MerakiClient, org_id: str, serials: List[str]) -> Dict[str, Dict[str, Any]]:
    usage_by_serial: Dict[str, Dict[str, Any]] = {}
    for batch in chunks(serials, 1000):
        params = [("perPage", 1000)] + array_params("serials", batch)
        payload = client.get_all_pages(f"/organizations/{org_id}/devices/cellular/data/usage/byDevice", params=params)
        for item in payload.get("items", []):
            usage_by_serial[item.get("serial")] = item
    return usage_by_serial


def get_tower_info(client: MerakiClient, org_id: str, serials: List[str]) -> Dict[str, Dict[str, Any]]:
    towers_by_serial: Dict[str, Dict[str, Any]] = {}
    for batch in chunks(serials, 1000):
        params = [("perPage", 1000)] + array_params("serials", batch)
        payload = client.get_all_pages(f"/organizations/{org_id}/devices/cellular/uplinks/towers/byDevice", params=params)
        for item in payload.get("items", []):
            towers_by_serial[item.get("serial")] = item
    return towers_by_serial


def get_history(client: MerakiClient, org_id: str, serials: List[str], timespan: Optional[float], interval: Optional[int], t0: Optional[str], t1: Optional[str]) -> Dict[str, List[Dict[str, Any]]]:
    history_by_serial: Dict[str, List[Dict[str, Any]]] = {}
    for batch in chunks(serials, 10):
        params: List[Tuple[str, Any]] = [("perPage", 10)] + array_params("serials", batch)
        if t0:
            params.append(("t0", t0))
        if t1:
            params.append(("t1", t1))
        if timespan is not None and not (t0 or t1):
            params.append(("timespan", timespan))
        if interval is not None:
            params.append(("interval", interval))
        payload = client.get_all_pages(f"/organizations/{org_id}/devices/cellular/data/usage/history/byDevice/byInterval", params=params)
        for item in payload.get("items", []):
            history_by_serial[item.get("serial")] = item.get("intervals", []) or []
    return history_by_serial


def flatten_slot_usage(current_usage_item: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    fields: Dict[str, Any] = {}
    if not current_usage_item:
        return fields
    for slot in current_usage_item.get("bySlot", []) or []:
        slot_name = slot.get("slot")
        if not slot_name:
            continue
        prefix = f"current_{slot_name}"
        fields[f"{prefix}_active"] = slot.get("isActive")
        fields[f"{prefix}_total_bytes"] = slot.get("total")
        fields[f"{prefix}_limit_bytes"] = slot.get("limit")
        fields[f"{prefix}_start_ts"] = slot.get("startTs")
        fields[f"{prefix}_end_ts"] = slot.get("endTs")
        fields[f"{prefix}_last_updated_at"] = slot.get("lastUpdatedAt")
    return fields


def build_rows(statuses: List[Dict[str, Any]], networks_by_id: Dict[str, Dict[str, Any]], current_usage_by_serial: Dict[str, Dict[str, Any]], tower_by_serial: Dict[str, Dict[str, Any]], history_by_serial: Optional[Dict[str, List[Dict[str, Any]]]]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    collected_at = datetime.now(timezone.utc).isoformat()

    for device in statuses:
        serial = device.get("serial")
        network_id = device.get("networkId")
        network = networks_by_id.get(network_id, {})
        uplinks = device.get("uplinks") or [{}]
        tower = tower_by_serial.get(serial, {})
        connection = tower.get("connection") or {}
        cell = connection.get("cell") or {}
        slot_fields = flatten_slot_usage(current_usage_by_serial.get(serial))
        intervals = (history_by_serial.get(serial) or [None]) if history_by_serial is not None else [None]

        for uplink in uplinks:
            signal_stat = uplink.get("signalStat") or {}
            roaming = uplink.get("roaming") or {}
            base_row = {
                "collected_at": collected_at,
                "network_id": network_id,
                "network_name": network.get("name"),
                "network_tags": ";".join(network.get("tags", []) or []),
                "device_serial": serial,
                "device_model": device.get("model"),
                "device_last_reported_at": device.get("lastReportedAt"),
                "uplink_interface": uplink.get("interface"),
                "uplink_status": uplink.get("status"),
                "provider": uplink.get("provider"),
                "connection_type": uplink.get("connectionType"),
                "signal_type": uplink.get("signalType"),
                "rsrp_dbm": signal_stat.get("rsrp"),
                "rsrq_db": signal_stat.get("rsrq"),
                "mcc": uplink.get("mcc"),
                "mnc": uplink.get("mnc"),
                "roaming_status": roaming.get("status"),
                "apn": uplink.get("apn"),
                "iccid": uplink.get("iccid"),
                "imsi": uplink.get("imsi"),
                "msisdn": uplink.get("msisdn"),
                "private_ip": uplink.get("ip"),
                "public_ip": uplink.get("publicIp"),
                "gateway": uplink.get("gateway"),
                "dns1": uplink.get("dns1"),
                "dns2": uplink.get("dns2"),
                "mtu": uplink.get("mtu"),
                "tower_cell_id": cell.get("id"),
                "tower_tac": connection.get("tac"),
            }
            base_row.update(slot_fields)

            for interval in intervals:
                row = dict(base_row)
                if interval:
                    usage = interval.get("usage") or {}
                    row["history_start_ts"] = interval.get("startTs")
                    row["history_end_ts"] = interval.get("endTs")
                    row["history_total_bytes"] = usage.get("total")
                    for sim in usage.get("bySim", []) or []:
                        name = sim.get("name")
                        if name:
                            row[f"history_{name}_bytes"] = sim.get("total")
                rows.append(row)
    return rows


def write_csv(path: str, rows: List[Dict[str, Any]]) -> None:
    fieldnames: List[str] = []
    seen = set()
    for row in rows:
        for key in row.keys():
            if key not in seen:
                seen.add(key)
                fieldnames.append(key)
    with open(path, "w", newline="", encoding="utf-8") as f:
        if not fieldnames:
            return
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export Meraki MG51E cellular gateway radio/uplink utilization across all sites in an organization.")
    parser.add_argument("--org-id", required=True, help="Meraki organization ID")
    parser.add_argument("--models", nargs="+", default=["MG51E"], help="Gateway models to include. Default: MG51E. Example: --models MG51E MG51")
    parser.add_argument("--output", default="mg51e_radio_utilization.csv", help="CSV output path")
    parser.add_argument("--json", dest="json_output", help="Optional JSON output path")
    parser.add_argument("--api-key", help=f"Meraki API key. Prefer {API_KEY_ENV} environment variable.")
    parser.add_argument("--base-url", default=BASE_URL, help="Meraki API base URL")
    parser.add_argument("--no-history", action="store_true", help="Skip historical usage endpoint")
    parser.add_argument("--no-towers", action="store_true", help="Skip latest tower/cell endpoint")
    parser.add_argument("--timespan", type=float, default=86400, help="Historical lookback in seconds. Max 2678400 / 31 days. Default: 86400. Ignored when t0/t1 set.")
    parser.add_argument("--interval", type=int, default=300, choices=[300, 1200, 14400, 86400], help="Historical bucket size in seconds. Default: 300.")
    parser.add_argument("--t0", help="Historical start timestamp, ISO 8601. Max lookback 366 days.")
    parser.add_argument("--t1", help="Historical end timestamp, ISO 8601. Max 31 days after t0.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    api_key = args.api_key or os.getenv(API_KEY_ENV)
    if not api_key:
        print(f"ERROR: Provide --api-key or set {API_KEY_ENV}.", file=sys.stderr)
        return 2

    client = MerakiClient(api_key=api_key, base_url=args.base_url)
    print(f"Loading networks for organization {args.org_id}...", file=sys.stderr)
    networks_by_id = get_network_map(client, args.org_id)
    print(f"Loading cellular gateway uplink statuses and filtering models: {', '.join(args.models)}...", file=sys.stderr)
    statuses = get_mg_uplink_statuses(client, args.org_id, args.models)
    serials = sorted({s.get("serial") for s in statuses if s.get("serial")})
    print(f"Found {len(serials)} matching gateway(s).", file=sys.stderr)

    if not serials:
        write_csv(args.output, [])
        if args.json_output:
            with open(args.json_output, "w", encoding="utf-8") as f:
                json.dump([], f, indent=2)
        print(f"No matching devices found. Wrote empty CSV: {args.output}", file=sys.stderr)
        return 0

    print("Loading current cellular data usage...", file=sys.stderr)
    current_usage_by_serial = get_current_usage(client, args.org_id, serials)

    tower_by_serial: Dict[str, Dict[str, Any]] = {}
    if not args.no_towers:
        print("Loading latest tower/cell info...", file=sys.stderr)
        tower_by_serial = get_tower_info(client, args.org_id, serials)

    history_by_serial: Optional[Dict[str, List[Dict[str, Any]]]] = None
    if not args.no_history:
        print("Loading historical cellular data usage...", file=sys.stderr)
        history_by_serial = get_history(client, args.org_id, serials, args.timespan, args.interval, args.t0, args.t1)

    rows = build_rows(statuses, networks_by_id, current_usage_by_serial, tower_by_serial, history_by_serial)
    write_csv(args.output, rows)
    print(f"Wrote {len(rows)} row(s) to {args.output}", file=sys.stderr)

    if args.json_output:
        with open(args.json_output, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2)
        print(f"Wrote JSON to {args.json_output}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
