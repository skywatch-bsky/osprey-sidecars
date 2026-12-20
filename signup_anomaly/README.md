# Signup anomaly sidecar

Detects anomalous PDS signup spikes using negative binomial (NB) statistics with Poisson fallback, at daily and hourly granularity, with Benjamini–Hochberg false-discovery-rate control.

## How it works

1. Queries `osprey_execution_results` for identity creation events
2. Builds dense, zero-filled baselines: rolling **median** (expected count) and dispersion factor (variance/mean ratio) over a sliding window of historical data
3. Tests each signup count against an NB or Poisson model:
   - **Negative binomial (NB):** method-of-moments fit when baseline is overdispersed (variance > mean); more conservative p-values than Poisson
   - **Poisson fallback:** when baseline is not overdispersed or dispersion is unknown
4. Falls back to population median baseline for new or low-activity PDS hosts (cold-start)
5. Adjusts raw p-values using Benjamini–Hochberg (BH) FDR per cycle and granularity; `q_value < threshold` flags anomaly
6. Writes scored results including p-value, q-value, and dispersion diagnostics to `pds_signup_anomalies`

Excluded hosts (`bsky.network`, `bridgy-fed.appspot.com`, `mostr.pub`) are never scored.

**Hourly baselines** use hour-of-day matching: each 1 a.m. today is compared to 1 a.m. yesterday, 1 a.m. two days ago, etc., preventing circadian patterns from inflating baselines.

## Usage

```bash
# Install dependencies
uv sync

# Run tests
uv run pytest

# Run locally
uv run python -m signup_anomaly.main

# Run via Docker
docker build -t signup-anomaly .
docker run signup-anomaly
```

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `OSPREY_CLICKHOUSE_HOST` | `localhost` | ClickHouse server host |
| `OSPREY_CLICKHOUSE_PORT` | `8123` | ClickHouse HTTP port |
| `OSPREY_CLICKHOUSE_USER` | `default` | ClickHouse username |
| `OSPREY_CLICKHOUSE_PASSWORD` | `clickhouse` | ClickHouse password |
| `OSPREY_CLICKHOUSE_DB` | `default` | Database name |
| `SIGNUP_ANOMALY_INTERVAL_SECONDS` | `3600` | Seconds between analysis cycles |
| `SIGNUP_ANOMALY_DAILY_P_THRESHOLD` | `0.01` | BH-FDR target (q-value threshold) for daily anomalies |
| `SIGNUP_ANOMALY_HOURLY_P_THRESHOLD` | `0.05` | BH-FDR target (q-value threshold) for hourly anomalies; hourly rows on a population baseline use the daily threshold instead |
| `SIGNUP_ANOMALY_BASELINE_DAYS` | `7` | Rolling window size (days) for baseline computation |
| `SIGNUP_ANOMALY_COLD_START_MIN_DAYS` | `3` | Minimum history days before a PDS uses its own baseline |
| `SIGNUP_ANOMALY_EXCLUDED_HOSTS` | `bsky.network,bridgy-fed.appspot.com,mostr.pub` | Comma-separated PDS hosts never scored |
| `SIGNUP_ANOMALY_SOURCE_TABLE` | `osprey_execution_results` | Source table name |
| `SIGNUP_ANOMALY_OUTPUT_TABLE` | `pds_signup_anomalies` | Output table name |


## OpenTelemetry

OpenTelemetry is disabled by default and is operational observability only, not durable domain audit data. Enabling it emits OTLP traces and metrics only; this sidecar does not start a Prometheus endpoint or require a collector unless telemetry is enabled.

Telemetry environment variables:

- `SIGNUP_ANOMALY_OTEL_ENABLED` (default `false`)
- `SIGNUP_ANOMALY_OTEL_SERVICE_NAME` (default `signup-anomaly`)
- `SIGNUP_ANOMALY_OTEL_SERVICE_VERSION` (default `0.1.0`)
- `SIGNUP_ANOMALY_OTEL_ENVIRONMENT` (default `local`)
- `SIGNUP_ANOMALY_OTEL_TRACES_ENABLED` (default follows `SIGNUP_ANOMALY_OTEL_ENABLED`)
- `SIGNUP_ANOMALY_OTEL_METRICS_ENABLED` (default follows `SIGNUP_ANOMALY_OTEL_ENABLED`)
- `OTEL_EXPORTER_OTLP_ENDPOINT` (optional collector endpoint used by the OTel SDK)

Keep telemetry low-cardinality. Never add DIDs, user IDs, account IDs, URLs/domains, quoted URIs, PDS hosts, rkeys, cluster IDs, sample values, table names, SQL/query text, ClickHouse credentials, or exception messages as attributes or metric labels. Package-specific forbidden values include: pds_host, sample_dids.
