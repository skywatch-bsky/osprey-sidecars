# Quote post overdispersion sidecar

Detects anomalous quote-post concentration targeting specific posts using negative-binomial volume tests and beta-binomial density tests with false-discovery-rate control.

## How it works

1. Queries `osprey_execution_results` for posts with embedded quote-post URIs
2. Builds dense, zero-filled volume and density baselines with rolling medians and variances
3. Scores quoted-post volume via negative binomial (with Poisson fallback) and sharer density via beta-binomial (with binomial fallback)
4. Applies Benjamini–Hochberg false-discovery-rate adjustment per signal per analysis cycle
5. Flags quoted posts where volume or density q-value falls below the FDR target
6. Writes scored results to `quote_overdispersion_results`

## Usage

```bash
# Install dependencies
uv sync

# Run tests
uv run pytest

# Run locally
uv run python -m quote_overdispersion.main

# Run via Docker
docker build -t quote-overdispersion .
docker run quote-overdispersion
```

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `OSPREY_CLICKHOUSE_HOST` | `localhost` | ClickHouse server host |
| `OSPREY_CLICKHOUSE_PORT` | `8123` | ClickHouse HTTP port |
| `OSPREY_CLICKHOUSE_USER` | `default` | ClickHouse username |
| `OSPREY_CLICKHOUSE_PASSWORD` | `clickhouse` | ClickHouse password |
| `OSPREY_CLICKHOUSE_DB` | `default` | Database name |
| `QUOTE_OVERDISPERSION_INTERVAL_SECONDS` | `900` | Seconds between analysis cycles |
| `QUOTE_OVERDISPERSION_VOLUME_P_THRESHOLD` | `0.05` | FDR target for volume anomalies (q-value threshold) |
| `QUOTE_OVERDISPERSION_DENSITY_P_THRESHOLD` | `0.05` | FDR target for density anomalies (q-value threshold) |
| `QUOTE_OVERDISPERSION_BASELINE_DAYS` | `7` | Rolling baseline window in days |
| `QUOTE_OVERDISPERSION_COLD_START_MIN_DAYS` | `1` | Minimum baseline days to use entity baseline |
| `QUOTE_OVERDISPERSION_MIN_SHARERS` | `3` | Minimum unique sharers required to score a quoted post in a scored bucket |
| `QUOTE_OVERDISPERSION_SOURCE_TABLE` | `osprey_execution_results` | Source table name |
| `QUOTE_OVERDISPERSION_OUTPUT_TABLE` | `quote_overdispersion_results` | Output table name |


## OpenTelemetry

OpenTelemetry is disabled by default and is operational observability only, not durable domain audit data. Enabling it emits OTLP traces and metrics only; this sidecar does not start a Prometheus endpoint or require a collector unless telemetry is enabled.

Telemetry environment variables:

- `QUOTE_OVERDISPERSION_OTEL_ENABLED` (default `false`)
- `QUOTE_OVERDISPERSION_OTEL_SERVICE_NAME` (default `quote-overdispersion`)
- `QUOTE_OVERDISPERSION_OTEL_SERVICE_VERSION` (default `0.1.0`)
- `QUOTE_OVERDISPERSION_OTEL_ENVIRONMENT` (default `local`)
- `QUOTE_OVERDISPERSION_OTEL_TRACES_ENABLED` (default follows `QUOTE_OVERDISPERSION_OTEL_ENABLED`)
- `QUOTE_OVERDISPERSION_OTEL_METRICS_ENABLED` (default follows `QUOTE_OVERDISPERSION_OTEL_ENABLED`)
- `OTEL_EXPORTER_OTLP_ENDPOINT` (optional collector endpoint used by the OTel SDK)

Keep telemetry low-cardinality. Never add DIDs, user IDs, account IDs, URLs/domains, quoted URIs, PDS hosts, rkeys, cluster IDs, sample values, table names, SQL/query text, ClickHouse credentials, or exception messages as attributes or metric labels. Package-specific forbidden values include: quoted_uri, sample_dids.
