# Osprey Sidecars

[Osprey](https://github.com/skywatch-bsky/skywatch-osprey) operators use these sidecars to detect anomalous signups, automated posting patterns, coordinated sharing, and duplicate flood spam. Each sidecar polls ClickHouse (`osprey_execution_results`) and writes results to its own output table.

## Install and run

These sidecars are background services for an Osprey deployment, not a standalone desktop application. ClickHouse is the database where Osprey stores event data. To wire the sidecars into an Osprey deployment as a git submodule, see [docs/deployment.md](docs/deployment.md). To change or test sidecar code locally, see [Developer setup](#developer-setup).

Before you start, make sure you have:

- A running ClickHouse instance with events in the `osprey_execution_results` table and a valid ClickHouse password.
- The output tables created from the SQL scripts in [clickhouse-init/](clickhouse-init/) for the six statistical sidecars. (`exact_dup_classifier` creates its own table automatically.)
- Docker with Docker Compose on the Osprey deployment host, or Python 3.14+ and `uv` (the Python project manager) for local runs.

Docker Compose starts services defined in a `docker-compose.yaml` file. Follow these steps to start the `signup-anomaly` sidecar in an existing Osprey deployment:

1. Open a terminal window on the deployment host. A terminal is a text window where you type commands.
2. Enter the Osprey deployment directory that contains `docker-compose.yaml`. Replace `/path/to/skywatch-osprey` with your deployment path.

   ```bash
   cd /path/to/skywatch-osprey
   ```

3. List the defined services to confirm `signup-anomaly` exists. If it is missing, see [Configuration and Docker Compose](#configuration-and-docker-compose).

   ```bash
   docker compose config --services
   ```

4. If your deployment does not already supply `CLICKHOUSE_PASSWORD`, set this environment variable in your terminal. An environment variable is a named value that Compose passes to the container.

   ```bash
   read -rsp 'ClickHouse password: ' CLICKHOUSE_PASSWORD
   printf '\n'
   export CLICKHOUSE_PASSWORD
   ```

5. Start the `signup-anomaly` service in the background.

   ```bash
   docker compose up -d signup-anomaly
   ```

6. Check the service logs to confirm startup.

   ```bash
   docker compose logs signup-anomaly
   ```

   Expected startup log line with the default interval:

   ```text
   starting signup-anomaly detector (interval=3600s)
   ```

   After a cycle finishes, the log shows the written row count or reports `no rows to score, skipping`. If the log shows `error during analysis cycle`, verify your ClickHouse settings and tables.

7. To stop only this sidecar, run:

   ```bash
   docker compose stop signup-anomaly
   ```

## Developer setup

Each sidecar is a standalone `uv` project. This repository is not a `uv` workspace.

Supported toolchain and versions from each sidecar `pyproject.toml` and `.python-version`:

- Python 3.14+ (`.python-version` pins `3.14`)
- `uv` with build backend `uv_build>=0.13.10,<0.14`
- Development tools: `pytest>=8.0`, `pytest-mock>=3.14`, `ruff>=0.9`, `ty>=0.0.1`
- ClickHouse with `osprey_execution_results` populated and the output table SQL from [clickhouse-init/](clickhouse-init/) applied

Follow these steps to set up and run a sidecar locally (using `signup_anomaly` as an example):

1. Clone the repository over SSH, or use the HTTPS URL `https://github.com/skywatch-bsky/osprey-sidecars.git`.

   ```bash
   git clone git@github.com:skywatch-bsky/osprey-sidecars.git
   ```

2. Enter the repository root directory.

   ```bash
   cd osprey-sidecars
   ```

3. Apply the required schema scripts from `clickhouse-init/` to your development ClickHouse database. For `signup_anomaly`, apply [clickhouse-init/02-signup-anomalies.sql](clickhouse-init/02-signup-anomalies.sql).
4. Enter the sidecar directory.

   ```bash
   cd signup_anomaly
   ```

5. Install the sidecar dependencies. Repeat this step inside each sidecar directory you work on.

   ```bash
   uv sync
   ```

6. Set the ClickHouse environment variables listed in [Configuration and Docker Compose](#configuration-and-docker-compose) for your local database.
7. Run the sidecar locally.

   ```bash
   uv run python -m signup_anomaly.main
   ```

   Expected startup log line:

   ```text
   starting signup-anomaly detector (interval=3600s)
   ```

   The process scores daily and hourly signups, writes rows to `pds_signup_anomalies`, and sleeps until the next cycle.

8. Press Ctrl+C to stop the sidecar after the current cycle.
9. Run the test suite, linter, and type checker from the sidecar directory.

   ```bash
   uv run pytest
   uv run ruff check
   uv run ty check
   ```

10. Return to the repository root.

    ```bash
    cd ..
    ```

11. Run the repository-level contract tests.

    ```bash
    uv run --with pytest pytest tests/test_repo_contracts.py
    ```

### Secrets and local configuration

Supply database and API credentials through environment variables or a secret manager. Never commit credentials to Git. `.gitignore` excludes `.env` files. If you store local secrets in a `.env` file, restrict its permissions to your user account:

```bash
chmod 600 .env
```

## Sidecars

| Sidecar | Detects | Method | ClickHouse output table |
|---|---|---|---|
| [account_entropy/](account_entropy/) | Automated posting patterns | Bias-corrected normalized Shannon entropy and inter-post interval CV | `account_entropy_results` |
| [signup_anomaly/](signup_anomaly/) | Anomalous Personal Data Server (PDS) signup spikes | Negative binomial or Poisson test on dense median baselines, BH-FDR | `pds_signup_anomalies` |
| [url_overdispersion/](url_overdispersion/) | Anomalous domain sharing | Negative binomial volume and beta-binomial density tests, BH-FDR per signal | `url_overdispersion_results` |
| [quote_overdispersion/](quote_overdispersion/) | Anomalous quote-post concentration | Negative binomial volume and beta-binomial density tests, BH-FDR per signal | `quote_overdispersion_results` |
| [url_cosharing/](url_cosharing/) | Coordinated URL sharing | TF-IDF cosine-similarity network, density-based dismantling, Leiden (CPM) | `url_cosharing_clusters` |
| [quote_cosharing/](quote_cosharing/) | Coordinated quote-posting | Leiden (CPM) on Newman-weighted co-sharing graph | `quote_cosharing_clusters` |
| [exact_dup_classifier/](exact_dup_classifier/) | Exact duplicate flood spam | TypeSafe Jev classification of `ExactDuplicateFloodRule` episodes | `exact_dup_flood_jev_results` |

## Architecture

All sidecars follow the Functional Core / Imperative Shell pattern. No sidecar imports from `osprey_worker` or from any other sidecar.

| Layer | Files | Role |
|---|---|---|
| Functional core | `config.py`, `queries.py`, `analyzer.py` | Pure functions for configuration parsing, SQL generation, and statistical computation |
| Imperative shell | `db.py`, `main.py` | I/O for the ClickHouse client, polling loop, and signal handling |

## Configuration and Docker Compose

Every sidecar reads ClickHouse connection details from environment variables. Check each sidecar's `config.py` for its complete variable list.

| Variable | Default | Purpose |
|---|---|---|
| `OSPREY_CLICKHOUSE_HOST` | `localhost` | ClickHouse server host |
| `OSPREY_CLICKHOUSE_PORT` | `8123` | ClickHouse HTTP port |
| `OSPREY_CLICKHOUSE_DB` | `default` | ClickHouse database name |

Pass database credentials with `OSPREY_CLICKHOUSE_USER` and `OSPREY_CLICKHOUSE_PASSWORD`. Six sidecars read their polling interval from `<PREFIX>_INTERVAL_SECONDS`, such as `SIGNUP_ANOMALY_INTERVAL_SECONDS`. The `exact_dup_classifier` sidecar reads `POLL_INTERVAL_SECONDS` instead.

Add the `x-` blocks at the top level of your Osprey `docker-compose.yaml` and merge the six entries into `services`. This example assumes your Compose file defines `clickhouse` and `clickhouse-init` services and places the sidecars under `./sidecars/`.

Make the deployment's `clickhouse-init` loop fail fast: as written it reports only the last script's exit status, so a failing script boots the stack half-initialized. A ready-to-use `docker-compose.override.yaml` is in [docs/deployment.md](docs/deployment.md).

```yaml
x-clickhouse-env: &clickhouse-env
  OSPREY_CLICKHOUSE_HOST: clickhouse
  OSPREY_CLICKHOUSE_PORT: "8123"
  OSPREY_CLICKHOUSE_USER: default
  OSPREY_CLICKHOUSE_PASSWORD: ${CLICKHOUSE_PASSWORD}
  OSPREY_CLICKHOUSE_DB: default

x-sidecar-base: &sidecar-base
  depends_on:
    clickhouse:
      condition: service_healthy
    clickhouse-init:
      condition: service_completed_successfully
  restart: unless-stopped

services:
  signup-anomaly:
    <<: *sidecar-base
    build:
      context: ./sidecars/signup_anomaly
      dockerfile: Dockerfile
    container_name: signup-anomaly
    environment:
      <<: *clickhouse-env
      SIGNUP_ANOMALY_INTERVAL_SECONDS: "3600"
      SIGNUP_ANOMALY_DAILY_P_THRESHOLD: "0.01"
      SIGNUP_ANOMALY_HOURLY_P_THRESHOLD: "0.05"
      SIGNUP_ANOMALY_EXCLUDED_HOSTS: bsky.network,bridgy-fed.appspot.com,mostr.pub

  url-overdispersion:
    <<: *sidecar-base
    build:
      context: ./sidecars/url_overdispersion
      dockerfile: Dockerfile
    container_name: url-overdispersion
    environment:
      <<: *clickhouse-env
      URL_OVERDISPERSION_INTERVAL_SECONDS: "900"
      URL_OVERDISPERSION_VOLUME_P_THRESHOLD: "0.01"
      URL_OVERDISPERSION_DENSITY_P_THRESHOLD: "0.01"
      URL_OVERDISPERSION_BASELINE_DAYS: "14"
      URL_OVERDISPERSION_COLD_START_MIN_DAYS: "3"
      URL_OVERDISPERSION_MIN_SHARERS: "3"

  account-entropy:
    <<: *sidecar-base
    build:
      context: ./sidecars/account_entropy
      dockerfile: Dockerfile
    container_name: account-entropy
    environment:
      <<: *clickhouse-env
      ACCOUNT_ENTROPY_INTERVAL_SECONDS: "3600"
      ACCOUNT_ENTROPY_WINDOW_DAYS: "7"
      ACCOUNT_ENTROPY_MIN_POSTS: "10"

  url-cosharing:
    <<: *sidecar-base
    build:
      context: ./sidecars/url_cosharing
      dockerfile: Dockerfile
    container_name: url-cosharing
    environment:
      <<: *clickhouse-env
      URL_COSHARING_INTERVAL_SECONDS: "3600"
      URL_COSHARING_RESOLUTION: "0.05"
      URL_COSHARING_MIN_CLUSTER_SIZE: "3"
      URL_COSHARING_JACCARD_THRESHOLD: "0.5"
      URL_COSHARING_EVOLUTION_WINDOW_DAYS: "7"

  quote-overdispersion:
    <<: *sidecar-base
    build:
      context: ./sidecars/quote_overdispersion
      dockerfile: Dockerfile
    container_name: quote-overdispersion
    environment:
      <<: *clickhouse-env
      QUOTE_OVERDISPERSION_INTERVAL_SECONDS: "900"
      QUOTE_OVERDISPERSION_VOLUME_P_THRESHOLD: "0.01"
      QUOTE_OVERDISPERSION_DENSITY_P_THRESHOLD: "0.01"
      QUOTE_OVERDISPERSION_BASELINE_DAYS: "14"
      QUOTE_OVERDISPERSION_COLD_START_MIN_DAYS: "3"
      QUOTE_OVERDISPERSION_MIN_SHARERS: "3"

  quote-cosharing:
    <<: *sidecar-base
    build:
      context: ./sidecars/quote_cosharing
      dockerfile: Dockerfile
    container_name: quote-cosharing
    environment:
      <<: *clickhouse-env
      QUOTE_COSHARING_INTERVAL_SECONDS: "3600"
      QUOTE_COSHARING_RESOLUTION: "0.05"
      QUOTE_COSHARING_MIN_EDGE_WEIGHT: "2"
      QUOTE_COSHARING_MIN_CLUSTER_SIZE: "3"
      QUOTE_COSHARING_JACCARD_THRESHOLD: "0.5"
      QUOTE_COSHARING_EVOLUTION_WINDOW_DAYS: "7"
```

The example above omits `exact_dup_classifier`. That sidecar also requires `TYPESAFE_API_KEY` (even when `DRY_RUN=true`) and `OZONE_*` credentials for live writes. See [exact_dup_classifier/README.md](exact_dup_classifier/README.md) for its configuration and operational limits.

### Account entropy thresholds

The `account_entropy` sidecar uses three threshold variables. It sets `is_bot_like` when `hourly_flag` is set and either `interval_flag` or `cv_flag` is set.

| Variable | Default | Condition |
|---|---|---|
| `ACCOUNT_ENTROPY_HOURLY_NORM_THRESHOLD` | `0.85` | Normalized hourly entropy >= threshold sets `hourly_flag` |
| `ACCOUNT_ENTROPY_INTERVAL_NORM_THRESHOLD` | `0.53` | Normalized interval entropy <= threshold sets `interval_flag` |
| `ACCOUNT_ENTROPY_CV_THRESHOLD` | `0.5` | Inter-post interval coefficient of variation <= threshold sets `cv_flag` |

### Statistical methodology

In `signup_anomaly`, `url_overdispersion`, and `quote_overdispersion`, `*_P_THRESHOLD` variables are False Discovery Rate (FDR) targets for the Benjamini–Hochberg correction. Thresholds in `account_entropy` and `P_TP_THRESHOLD` in `exact_dup_classifier` are fixed cutoffs, not FDR targets. See [docs/calibration.md](docs/calibration.md) for post-deploy validation queries, provisional metric ranges, and tuning guidance.

## Python runtime and free threading (PEP 703)

All sidecars run the standard CPython 3.14 build in production. Free-threaded (`3.14t`) compatibility was tested on `2026-11-28`, and results are recorded in [tests/ft_results.json](tests/ft_results.json). Every sidecar stopped before the guarded test suite, so none is verified for free threading.

| Sidecars | Classification | Evidence |
|---|---|---|
| `account_entropy`, `signup_anomaly`, `url_overdispersion`, `quote_overdispersion`, `exact_dup_classifier` | BLOCKED-RUNTIME | Importing `grpc._cython.cygrpc` (from `opentelemetry-exporter-otlp`) re-enabled the GIL on `3.14t`. The guarded suite did not run. |
| `url_cosharing`, `quote_cosharing` | BLOCKED-DEPENDENCY | `igraph` and `leidenalg` ship only stable-ABI wheels, which `3.14t` cannot load. Building `leidenalg` from source failed on limited-API incompatibility. |

These sidecars do not use the `clickhouse-connect` 1.x async client (`get_async_client`). It is not adopted because every sidecar runs a synchronous polling loop.

Both blockers live in third-party dependencies. To re-evaluate a sidecar after those dependencies add free-threading support, run these steps inside its directory:

1. Sync dependencies with the free-threaded Python build.

   ```bash
   uv sync --python 3.14t
   ```

2. If dependency sync succeeds, run the GIL-guarded test suite. Replace `<repo-root>` with the absolute path to the repository root.

   ```bash
   PYTHONPATH=<repo-root>/tools uv run --python 3.14t pytest -p ft_guard
   ```

3. Restore the standard Python 3.14 build, even if a previous step failed.

   ```bash
   uv sync --python 3.14
   ```
