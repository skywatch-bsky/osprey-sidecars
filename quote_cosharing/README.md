# Quote post co-sharing graph sidecar

Identifies clusters of accounts that quote-post the same target URIs within the same day using Leiden community detection with Newman-weighted edges to prevent viral quoted URIs from dominating cluster formation.

## How it works

1. Reads from `quote_cosharing_pairs`, populated by a daily-refreshing ClickHouse materialized view from `osprey_execution_results`. The view only forms pairs for quoted URIs with at least 3 distinct same-day quoters. Each cycle reads yesterday's pairs only; the pairs table's 7-day TTL is retention, not an analysis window.
2. Builds a weighted co-sharing graph where:
   - **Raw weight** (co-quote count): Used for `min_edge_weight` filtering and investigations
   - **Newman weight** (Σ 1/(k_uri − 1)): Used by Leiden clustering to down-weight viral quoted URIs
3. Runs Leiden community detection optimized on Newman weights to identify clusters
4. Computes per-cluster metrics and tracks cluster stability via Jaccard similarity between daily membership snapshots
5. Writes results to `quote_cosharing_clusters` (cluster `total_weight` is the raw co-quote sum) and daily membership snapshots to `quote_cosharing_membership`

## Usage

```bash
# Install dependencies
uv sync

# Run tests
uv run pytest

# Run locally
uv run python -m quote_cosharing.main

# Run via Docker
docker build -t quote-cosharing .
docker run quote-cosharing
```

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `OSPREY_CLICKHOUSE_HOST` | `localhost` | ClickHouse server host |
| `OSPREY_CLICKHOUSE_PORT` | `8123` | ClickHouse HTTP port |
| `OSPREY_CLICKHOUSE_USER` | `default` | ClickHouse username |
| `OSPREY_CLICKHOUSE_PASSWORD` | `clickhouse` | ClickHouse password |
| `OSPREY_CLICKHOUSE_DB` | `default` | Database name |
| `QUOTE_COSHARING_INTERVAL_SECONDS` | `3600` | Seconds between analysis cycles |
| `QUOTE_COSHARING_RESOLUTION` | `0.05` | Leiden CPM resolution parameter |
| `QUOTE_COSHARING_MIN_EDGE_WEIGHT` | `2` | Minimum raw co-quote weight for a pair to enter the graph |
| `QUOTE_COSHARING_MIN_CLUSTER_SIZE` | `3` | Minimum members required to keep a cluster |
| `QUOTE_COSHARING_MIN_COSHARERS` | `3` | Parsed but not applied by the current pipeline; the pairs materialized view already requires at least 3 distinct quoters per URI |
| `QUOTE_COSHARING_JACCARD_THRESHOLD` | `0.5` | Minimum Jaccard similarity to match a previous-day cluster during evolution tracking |
| `QUOTE_COSHARING_EVOLUTION_WINDOW_DAYS` | `7` | Days of prior membership snapshots considered for evolution matching |
| `QUOTE_COSHARING_SOURCE_TABLE` | `osprey_execution_results` | Source table name |
| `QUOTE_COSHARING_PAIRS_TABLE` | `quote_cosharing_pairs` | Pairs table name override |
| `QUOTE_COSHARING_CLUSTERS_TABLE` | `quote_cosharing_clusters` | Clusters table name override |
| `QUOTE_COSHARING_MEMBERSHIP_TABLE` | `quote_cosharing_membership` | Membership table name override |

## Output schema

- `quote_cosharing_pairs` — account co-quote pairs generated daily by the materialized view (TTL 7 days)
- `quote_cosharing_clusters` — cluster results with member count, metrics, and evolution tracking
- `quote_cosharing_membership` — daily membership snapshots per cluster (TTL 7 days)


## OpenTelemetry

OpenTelemetry is disabled by default and is operational observability only, not durable domain audit data. Enabling it emits OTLP traces and metrics only; this sidecar does not start a Prometheus endpoint or require a collector unless telemetry is enabled.

Telemetry environment variables:

- `QUOTE_COSHARING_OTEL_ENABLED` (default `false`)
- `QUOTE_COSHARING_OTEL_SERVICE_NAME` (default `quote-cosharing`)
- `QUOTE_COSHARING_OTEL_SERVICE_VERSION` (default `0.1.0`)
- `QUOTE_COSHARING_OTEL_ENVIRONMENT` (default `local`)
- `QUOTE_COSHARING_OTEL_TRACES_ENABLED` (default follows `QUOTE_COSHARING_OTEL_ENABLED`)
- `QUOTE_COSHARING_OTEL_METRICS_ENABLED` (default follows `QUOTE_COSHARING_OTEL_ENABLED`)
- `OTEL_EXPORTER_OTLP_ENDPOINT` (optional collector endpoint used by the OTel SDK)

Keep telemetry low-cardinality. Never add DIDs, user IDs, account IDs, URLs/domains, quoted URIs, PDS hosts, rkeys, cluster IDs, sample values, table names, SQL/query text, ClickHouse credentials, or exception messages as attributes or metric labels. Package-specific forbidden values include: did, shared_uris, cluster_id.
