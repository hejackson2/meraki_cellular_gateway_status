# Meraki MG51E Radio/Uplink Utilization Exporter

`meraki_mg51e_radio_utilization.py` queries the Cisco Meraki Dashboard API for MG51E 5G cellular gateways across all networks/sites in a Meraki organization and exports the available radio/uplink telemetry to CSV, with optional JSON output.

## Purpose

The script helps report on MG51E cellular gateway status and usage across an entire organization. It collects available Meraki cellular telemetry such as:

- Network/site name and network ID
- Device serial and model
- Uplink status
- Cellular provider
- Connection type and signal type
- RSRP and RSRQ signal metrics
- APN, ICCID, IMSI, and MSISDN where available
- Private/public IP and gateway information
- Current cellular data usage by SIM slot
- Optional historical cellular data usage by interval
- Optional latest cellular tower/cell information

> Note: Meraki Dashboard API does not currently appear to expose a cellular MG "radio utilization percentage" equivalent to Wi-Fi channel utilization. This script reports the closest available telemetry: cellular uplink/radio status, signal quality, cellular data usage, and tower/cell details.

## Requirements

- Python 3.8 or later recommended
- Cisco Meraki Dashboard API key
- API access enabled for the target Meraki organization
- Read permissions for the organization

The script uses only Python standard-library modules. No external Python packages are required.

## API Key

Preferred method:

```bash
export MERAKI_DASHBOARD_API_KEY="your_api_key_here"
```

You can also pass the key with `--api-key`, but the environment variable is safer because it avoids putting the key in shell history.

## Find Your Organization ID

List organizations available to your API key:

```bash
curl -s \
  -H "X-Cisco-Meraki-API-Key: $MERAKI_DASHBOARD_API_KEY" \
  -H "Accept: application/json" \
  https://api.meraki.com/api/v1/organizations
```

Use the `id` value from the response:

```json
[
  {
    "id": "123456789012345678",
    "name": "Example Organization"
  }
]
```

## Basic Usage

```bash
python3 meraki_mg51e_radio_utilization.py --org-id 123456789012345678
```

Default behavior:

- Filters for model `MG51E`
- Writes CSV to `mg51e_radio_utilization.csv`
- Includes current cellular data usage
- Includes latest tower/cell information
- Includes historical cellular usage for the last 24 hours at 5-minute intervals

## Examples

### Custom CSV output

```bash
python3 meraki_mg51e_radio_utilization.py \
  --org-id 123456789012345678 \
  --output mg51e_report.csv
```

### Include MG51E and MG51

```bash
python3 meraki_mg51e_radio_utilization.py \
  --org-id 123456789012345678 \
  --models MG51E MG51
```

### Write CSV and JSON

```bash
python3 meraki_mg51e_radio_utilization.py \
  --org-id 123456789012345678 \
  --output mg51e_radio_utilization.csv \
  --json mg51e_radio_utilization.json
```

### Faster current-state-only report

```bash
python3 meraki_mg51e_radio_utilization.py \
  --org-id 123456789012345678 \
  --no-history \
  --no-towers
```

### Skip historical usage only

```bash
python3 meraki_mg51e_radio_utilization.py \
  --org-id 123456789012345678 \
  --no-history
```

### Query 7 days of historical data with daily buckets

```bash
python3 meraki_mg51e_radio_utilization.py \
  --org-id 123456789012345678 \
  --timespan 604800 \
  --interval 86400
```

### Query a specific time range

```bash
python3 meraki_mg51e_radio_utilization.py \
  --org-id 123456789012345678 \
  --t0 2026-07-01T00:00:00Z \
  --t1 2026-07-02T00:00:00Z \
  --interval 300
```

## Command-Line Options

```text
--org-id ORG_ID
    Required. Meraki organization ID.

--models MODELS [MODELS ...]
    Gateway models to include. Default: MG51E.

--output OUTPUT
    CSV output path. Default: mg51e_radio_utilization.csv

--json JSON_OUTPUT
    Optional JSON output path.

--api-key API_KEY
    Meraki API key. Prefer MERAKI_DASHBOARD_API_KEY.

--base-url BASE_URL
    Meraki API base URL. Default: https://api.meraki.com/api/v1

--no-history
    Skip historical cellular usage lookup.

--no-towers
    Skip latest tower/cell lookup.

--timespan TIMESPAN
    Historical lookback in seconds. Default: 86400. Maximum: 2678400 seconds / 31 days.

--interval {300,1200,14400,86400}
    Historical bucket size in seconds. Default: 300.

--t0 T0
    Historical start timestamp in ISO 8601 format.

--t1 T1
    Historical end timestamp in ISO 8601 format.
```

## Output Columns

The CSV can include columns such as:

```text
collected_at
network_id
network_name
network_tags
device_serial
device_model
device_last_reported_at
uplink_interface
uplink_status
provider
connection_type
signal_type
rsrp_dbm
rsrq_db
mcc
mnc
roaming_status
apn
iccid
imsi
msisdn
private_ip
public_ip
gateway
dns1
dns2
mtu
tower_cell_id
tower_tac
current_sim1_active
current_sim1_total_bytes
current_sim1_limit_bytes
current_sim1_start_ts
current_sim1_end_ts
current_sim1_last_updated_at
history_start_ts
history_end_ts
history_total_bytes
history_sim1_bytes
history_sim2_bytes
```

Actual columns vary based on what the Meraki API returns and which options are enabled.

## API Endpoints Used

- `GET /organizations/{organizationId}/networks`
- `GET /organizations/{organizationId}/cellularGateway/uplink/statuses`
- `GET /organizations/{organizationId}/devices/cellular/data/usage/byDevice`
- `GET /organizations/{organizationId}/devices/cellular/data/usage/history/byDevice/byInterval`
- `GET /organizations/{organizationId}/devices/cellular/uplinks/towers/byDevice`

## Notes

- The script handles Meraki API pagination.
- The script retries on HTTP `429` rate-limit responses using `Retry-After`.
- Historical usage supports a maximum timespan of 31 days per API request.
- Historical usage requests are batched because the API allows a maximum of 10 serials per request.
- Current usage and tower lookups are batched with up to 1000 serials per request.
- Tower data may be refreshed by Meraki at most once every 90 minutes.

## Troubleshooting

### Missing API key

```text
ERROR: Provide --api-key or set MERAKI_DASHBOARD_API_KEY.
```

Fix:

```bash
export MERAKI_DASHBOARD_API_KEY="your_api_key_here"
```

### Invalid or unauthorized organization ID

If you receive `403` or `404`, confirm:

- API access is enabled in Dashboard
- Your API key has access to the organization
- `--org-id` is the API organization `id`

### Script runs slowly

Historical usage calls can take longer with many devices and 5-minute intervals. Use `--no-history` for a faster report.

## Validate the Script

```bash
python3 -m py_compile meraki_mg51e_radio_utilization.py
python3 meraki_mg51e_radio_utilization.py --help
```

## Security

- Do not commit API keys to source control.
- Prefer `MERAKI_DASHBOARD_API_KEY` instead of `--api-key`.
- Treat CSV/JSON output as sensitive if it includes SIM, ICCID, IMSI, MSISDN, public IP, or network metadata.
