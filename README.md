# Osprey Sidecars

Statistical detection sidecars for the [Osprey](https://github.com/skywatch-bsky/skywatch-osprey) AT Protocol moderation engine. Each sidecar polls ClickHouse (osprey_execution_results), runs a detection algorithm, and writes results to its own output table.

## Architecture

All sidecars follow Functional Core / Imperative Shell:

| Layer | Files | Role |
|-------|-------|------|
| Core | `config.py`, `queries.py`, `analyzer.py` | Pure functions — config parsing, SQL generation, statistical computation |
| Shell | `db.py`, `main.py` | I/O — ClickHouse client, polling loop, signal handling |

No sidecar imports from `osprey_worker` or from any other sidecar.

## Sidecars

| Sidecar | Detects | Method | Output Table |
|---------|---------|--------|--------------|
| [account_entropy](account_entropy/) | Automated posting patterns | Bias-corrected normalized entropy + interval CV | `account_entropy_results` |
| [signup_anomaly](signup_anomaly/) | Anomalous PDS signup spikes | Negative binomial / Poisson on dense median baselines, BH-FDR | `pds_signup_anomalies` |
| [url_overdispersion](url_overdispersion/) | Anomalous domain sharing | NB volume + beta-binomial density, BH-FDR per signal | `url_overdispersion_results` |
| [quote_overdispersion](quote_overdispersion/) | Anomalous quote-post concentration | NB volume + beta-binomial density, BH-FDR per signal | `quote_overdispersion_results` |
| [url_cosharing](url_cosharing/) | Coordinated URL sharing | TF-IDF cosine-similarity network + density-based dismantling, Leiden (CPM) on the coordinated core | `url_cosharing_clusters` |
| [quote_cosharing](quote_cosharing/) | Coordinated quote-posting | Leiden (CPM) on Newman-weighted co-sharing graph | `quote_cosharing_clusters` |
| [exact_dup_classifier](exact_dup_classifier/) | Exact duplicate flood spam | TypeSafe Jev classification of `ExactDuplicateFloodRule` episodes | `exact_dup_flood_jev_results` |

## Requirements

- Python 3.14+ (managed by uv)
- [uv](https://docs.astral.sh/uv/) package manager
- ClickHouse with `osprey_execution_results` table populated

## Python runtime and free threading (PEP 703)

All sidecars run the **standard CPython 3.14 build** in production. The sidecars are synchronous polling daemons, so free-threading would not benefit them; one uniform runtime is preferred. Free-threaded (3.14t) compatibility was **evaluated by execution** on 2026-11-28, running each sidecar through the same sequential stages: sync dependencies on 3.14t, a GIL-stays-off import smoke, then the test suite under a GIL-guarded pytest plugin (`tools/ft_guard.py`) with a real enabled-OpenTelemetry path test per sidecar. Every sidecar stopped before the guarded suite — the five non-graph sidecars at the import smoke, the two graph sidecars at dependency resolution — so none is classified free-threading-VERIFIED. Observed results (machine-readable record in `tests/ft_results.json`):

| Sidecars | Classification | Evidence |
|---|---|---|
| `account_entropy`, `signup_anomaly`, `url_overdispersion`, `quote_overdispersion`, `exact_dup_classifier` | BLOCKED-RUNTIME | Import on 3.14t re-enabled the GIL for `grpc._cython.cygrpc` — an `opentelemetry-exporter-otlp` dependency that has not declared free-threading support — so the guarded suite never ran. |
| `url_cosharing`, `quote_cosharing` | BLOCKED-DEPENDENCY | igraph and leidenalg ship stable-ABI (limited-API) wheels only, which free-threaded builds cannot load; a 3.14t source build of leidenalg fails with `#error "The limited API is not currently supported in the free-threaded build"`. |

Both blocks sit in dependencies, not in sidecar code. If grpcio and igraph/leidenalg gain free-threaded support, re-run the harness to re-evaluate:

```bash
cd <sidecar_dir>
uv sync --python 3.14t
PYTHONPATH=<repo-root>/tools uv run --python 3.14t pytest -p ft_guard
uv sync --python 3.14  # restore the standard build and verify the GIL is enabled again
```

The native async client of clickhouse-connect 1.x (`get_async_client`) is deliberately **not adopted**: no sidecar has an async runtime.

## Quick start

```bash
# Run a sidecar locally
cd <sidecar_dir>
uv sync
uv run python -m signup_anomaly.main

# Run tests
uv run pytest

# Lint and type check
uv run ruff check
uv run ty check

# Run via Docker Compose (from the main Osprey repo)
docker compose up <service-name>
```

## Environment variables

Each sidecar reads ClickHouse connection details from environment variables. Check each sidecar's `config.py` for the full set of environment variables.

Common ClickHouse connection variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `OSPREY_CLICKHOUSE_HOST` | `localhost` | ClickHouse server host |
| `OSPREY_CLICKHOUSE_PORT` | `8123` | ClickHouse HTTP port |
| `OSPREY_CLICKHOUSE_DB` | `default` | ClickHouse database name |

Polling-interval variables are sidecar-specific: most sidecars read `<PREFIX>_INTERVAL_SECONDS` (see the compose example below); `exact_dup_classifier` reads `POLL_INTERVAL_SECONDS`.

Add the following to your Osprey docker-compose.yaml

```yaml
  signup-anomaly:
    build:
      context: ./sidecars/signup_anomaly
      dockerfile: Dockerfile
    container_name: signup-anomaly
    depends_on:
      clickhouse:
        condition: service_healthy
      clickhouse-init:
        condition: service_completed_successfully
    environment:
      - OSPREY_CLICKHOUSE_HOST=clickhouse
      - OSPREY_CLICKHOUSE_PORT=8123
      - OSPREY_CLICKHOUSE_USER=default
      - OSPREY_CLICKHOUSE_PASSWORD=${CLICKHOUSE_PASSWORD}
      - OSPREY_CLICKHOUSE_DB=default
      - SIGNUP_ANOMALY_INTERVAL_SECONDS=3600
      - SIGNUP_ANOMALY_DAILY_P_THRESHOLD=0.01
      - SIGNUP_ANOMALY_HOURLY_P_THRESHOLD=0.05
      - SIGNUP_ANOMALY_EXCLUDED_HOSTS=bsky.network,bridgy-fed.appspot.com,mostr.pub
    restart: unless-stopped

  url-overdispersion:
    build:
      context: ./sidecars/url_overdispersion
      dockerfile: Dockerfile
    container_name: url-overdispersion
    depends_on:
      clickhouse:
        condition: service_healthy
      clickhouse-init:
        condition: service_completed_successfully
    environment:
      - OSPREY_CLICKHOUSE_HOST=clickhouse
      - OSPREY_CLICKHOUSE_PORT=8123
      - OSPREY_CLICKHOUSE_USER=default
      - OSPREY_CLICKHOUSE_PASSWORD=${CLICKHOUSE_PASSWORD}
      - OSPREY_CLICKHOUSE_DB=default
      - URL_OVERDISPERSION_INTERVAL_SECONDS=900
      - URL_OVERDISPERSION_VOLUME_P_THRESHOLD=0.01
      - URL_OVERDISPERSION_DENSITY_P_THRESHOLD=0.01
      - URL_OVERDISPERSION_BASELINE_DAYS=14
      - URL_OVERDISPERSION_COLD_START_MIN_DAYS=3
      - URL_OVERDISPERSION_MIN_SHARERS=3
    restart: unless-stopped

  account-entropy:
    build:
      context: ./sidecars/account_entropy
      dockerfile: Dockerfile
    container_name: account-entropy
    depends_on:
      clickhouse:
        condition: service_healthy
      clickhouse-init:
        condition: service_completed_successfully
    environment:
      - OSPREY_CLICKHOUSE_HOST=clickhouse
      - OSPREY_CLICKHOUSE_PORT=8123
      - OSPREY_CLICKHOUSE_USER=default
      - OSPREY_CLICKHOUSE_PASSWORD=${CLICKHOUSE_PASSWORD}
      - OSPREY_CLICKHOUSE_DB=default
      - ACCOUNT_ENTROPY_INTERVAL_SECONDS=3600
      - ACCOUNT_ENTROPY_WINDOW_DAYS=7
      - ACCOUNT_ENTROPY_MIN_POSTS=10
      # Tuning thresholds (ACCOUNT_ENTROPY_*_NORM_THRESHOLD,
      # ACCOUNT_ENTROPY_CV_THRESHOLD): see "account_entropy thresholds" below.
    restart: unless-stopped

  url-cosharing:
    build:
      context: ./sidecars/url_cosharing
      dockerfile: Dockerfile
    container_name: url-cosharing
    depends_on:
      clickhouse:
        condition: service_healthy
      clickhouse-init:
        condition: service_completed_successfully
    environment:
      - OSPREY_CLICKHOUSE_HOST=clickhouse
      - OSPREY_CLICKHOUSE_PORT=8123
      - OSPREY_CLICKHOUSE_USER=default
      - OSPREY_CLICKHOUSE_PASSWORD=${CLICKHOUSE_PASSWORD}
      - OSPREY_CLICKHOUSE_DB=default
      - URL_COSHARING_INTERVAL_SECONDS=3600
      - URL_COSHARING_RESOLUTION=0.05
      - URL_COSHARING_MIN_CLUSTER_SIZE=3
      - URL_COSHARING_JACCARD_THRESHOLD=0.5
      - URL_COSHARING_EVOLUTION_WINDOW_DAYS=7
    restart: unless-stopped

  quote-overdispersion:
    build:
      context: ./sidecars/quote_overdispersion
      dockerfile: Dockerfile
    container_name: quote-overdispersion
    depends_on:
      clickhouse:
        condition: service_healthy
      clickhouse-init:
        condition: service_completed_successfully
    environment:
      - OSPREY_CLICKHOUSE_HOST=clickhouse
      - OSPREY_CLICKHOUSE_PORT=8123
      - OSPREY_CLICKHOUSE_USER=default
      - OSPREY_CLICKHOUSE_PASSWORD=${CLICKHOUSE_PASSWORD}
      - OSPREY_CLICKHOUSE_DB=default
      - QUOTE_OVERDISPERSION_INTERVAL_SECONDS=900
      - QUOTE_OVERDISPERSION_VOLUME_P_THRESHOLD=0.01
      - QUOTE_OVERDISPERSION_DENSITY_P_THRESHOLD=0.01
      - QUOTE_OVERDISPERSION_BASELINE_DAYS=14
      - QUOTE_OVERDISPERSION_COLD_START_MIN_DAYS=3
      - QUOTE_OVERDISPERSION_MIN_SHARERS=3
    restart: unless-stopped

  quote-cosharing:
    build:
      context: ./sidecars/quote_cosharing
      dockerfile: Dockerfile
    container_name: quote-cosharing
    depends_on:
      clickhouse:
        condition: service_healthy
      clickhouse-init:
        condition: service_completed_successfully
    environment:
      - OSPREY_CLICKHOUSE_HOST=clickhouse
      - OSPREY_CLICKHOUSE_PORT=8123
      - OSPREY_CLICKHOUSE_USER=default
      - OSPREY_CLICKHOUSE_PASSWORD=${CLICKHOUSE_PASSWORD}
      - OSPREY_CLICKHOUSE_DB=default
      - QUOTE_COSHARING_INTERVAL_SECONDS=3600
      - QUOTE_COSHARING_RESOLUTION=0.05
      - QUOTE_COSHARING_MIN_EDGE_WEIGHT=2
      - QUOTE_COSHARING_MIN_CLUSTER_SIZE=3
      - QUOTE_COSHARING_JACCARD_THRESHOLD=0.5
      - QUOTE_COSHARING_EVOLUTION_WINDOW_DAYS=7
    restart: unless-stopped
```

The compose example above covers the six sidecars shown. `exact_dup_classifier` is not included: it additionally requires `TYPESAFE_API_KEY` (needed even in dry-run, since TypeSafe classifies every episode) and the `OZONE_*` credentials for live writes. See [exact_dup_classifier/README.md](exact_dup_classifier/README.md) for its configuration and operational limits.

### account_entropy thresholds

Account entropy sidecar uses three normalized threshold environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `ACCOUNT_ENTROPY_HOURLY_NORM_THRESHOLD` | `0.85` | Hourly entropy ≥ this triggers hourly_flag (normalized to [0, 1]) |
| `ACCOUNT_ENTROPY_INTERVAL_NORM_THRESHOLD` | `0.53` | Interval entropy ≤ this triggers interval_flag (normalized to [0, 1]) |
| `ACCOUNT_ENTROPY_CV_THRESHOLD` | `0.5` | Coefficient of variation ≤ this triggers cv_flag |

### Statistical methodology

See [docs/calibration.md](docs/calibration.md) for post-deploy validation queries, healthy metric ranges, and tuning guidance for all sidecars. In `signup_anomaly`, `url_overdispersion`, and `quote_overdispersion`, the `*_P_THRESHOLD` variables are FDR (False Discovery Rate) targets used in the Benjamini–Hochberg multiple-comparison correction. Thresholds elsewhere are plain fixed cutoffs, not FDR targets: `account_entropy`'s `*_NORM_THRESHOLD` and `ACCOUNT_ENTROPY_CV_THRESHOLD`, and `exact_dup_classifier`'s `P_TP_THRESHOLD` (documented as explicitly not an FDR target).
