# URL Overdispersion Sidecar

Last verified: 2026-12-20

## Purpose

Detects anomalous domain sharing patterns using dispersion-aware statistical tests and false-discovery-rate control. Reads from `osprey_execution_results`, writes scored results to `url_overdispersion_results` with volume and density anomaly scores.

## Architecture

Functional Core / Imperative Shell:
- `config.py` — env var parsing into frozen dataclasses (Core)
- `counts.py` — negative-binomial volume test with Poisson fallback (Core)
- `density.py` — beta-binomial sharer-density test with binomial fallback (Core)
- `fdr.py` — Benjamini–Hochberg false-discovery-rate adjustment (Core)
- `queries.py` — SQL query generation for dense, zero-filled baselines with rolling medians and variances (Core)
- `analyzer.py` — two-pass scoring with per-signal BH-FDR control and baseline selection (Core)
- `db.py` — ClickHouse client wrapper with row fetch and result insert (Shell)
  - Creates the ClickHouse client with `compress=False` to avoid response-decompression corruption with clickhouse-connect 1.13 / ClickHouse server 24.1.
- `main.py` — polling loop, signal handling (Shell)

## Contract

- **Input:** `osprey_execution_results` (posts with URLs, filtered to `Collection = 'app.bsky.feed.post'` and `OperationKind = 'create'`)
- **Output:** `url_overdispersion_results` (scored domains per time bucket with volume and density anomaly scores, q-values, and diagnostic columns)
- **Dependencies:** ClickHouse (`clickhouse-connect`) for data; `scipy` for the NB/Poisson/beta-binomial/binomial distributions in `counts.py` and `density.py`. No imports from osprey_worker or other sidecars.

## Methodology

### Volume Testing
- **Baseline:** Median daily share count (rolling 14-day window, densified with zeros)
- **Test:** Negative binomial with method-of-moments dispersion factor; Poisson when variance ≤ mean
- **One-sided:** Upper tail (high volume anomaly)

### Density Testing
- **Baseline:** Mean sharer density within entity baseline (0–1 range), or population median
- **Test:** Beta-binomial with method-of-moments α/β; binomial when variance exceeds ceiling
- **One-sided:** Upper tail (high concentration anomaly)
- **Known approximation:** First share is always unique (dependent event); model treats all sharers as independent

### Baseline Selection
- **Entity baseline:** Used when ≥ 3 days of rolling data exist AND rolling median volume > 0 AND rolling mean density > 0
- **Population baseline:** Used when entity baseline unavailable; computed over today's scored domains in the same batch
- **Fallback:** Returns zero baseline (p-value = 1.0 for all tests)

### FDR Control
- **Two-pass per cycle:** Score all rows with raw p-values, then adjust volume and density separately via Benjamini–Hochberg
- **Per-signal decision:** Anomaly when volume q-value < target OR density q-value < target
- **Granularity separation:** Daily and hourly cycles run independently; each produces a separate BH family
- **Population scope:** Population medians computed only over today's scored entities (≥ 3 unique sharers)

### Baseline Densification
- **Dense grid:** All (domain, day) pairs from first-seen through today, with zero volume/NULL density for inactive days
- **min_sharers isolation:** Applied only to today's scored rows (the final WHERE clause), not to historical baseline construction
- **Rolling window:** 14 preceding daily buckets for the entity lookback; the hourly lookback uses `URL_OVERDISPERSION_BASELINE_DAYS` (default 14) preceding same-hour-of-day buckets, partitioned by `domain` and hour-of-day
- **Window sampling:** arraySlice caps samples at up to 5 user IDs and up to 5 URLs per (domain, bucket); `groupArray` does not order rows before slicing, so the samples are not deterministic

## Output Columns

Scored results include volume and density p-values, q-values, and four diagnostic columns for post-deploy calibration:
- `rolling_volume_median`, `rolling_volume_variance`: Median volume and variance from entity baseline
- `rolling_density_mean`, `rolling_density_variance`: Mean and variance of sharer density from entity baseline

These columns support recomputing the density test's beta-binomial parameters (method-of-moments α/β from the stored rolling density mean and variance) and the volume test's expected count (the stored median) without re-fetching baselines. The volume dispersion factor cannot be recomputed from stored columns alone: it is `rolling_volume_variance / rolling_volume_mean`, and `rolling_volume_mean` is computed in the baseline query but is not persisted.

## Commands

- `cd url_overdispersion && uv run pytest` — Run tests
- `cd url_overdispersion && uv run ty check` — Type check
- `docker compose up url-overdispersion` — Run via compose from the `skywatch-osprey` deployment repo (its `docker-compose.yaml` defines this service, builds it from `sidecars/url_overdispersion`, and sets its environment inline)


## OpenTelemetry

`telemetry.py` is imperative shell. Functional core modules must not import OpenTelemetry; keep OTel setup and span/metric helpers in `telemetry.py` and orchestration calls in `main.py`.

Allowed dimensions are fixed stage names, coarse counts, booleans, granularity where applicable, `window_days` where applicable, and `error.type`. Do not emit high-cardinality or sensitive values, including domain, sample_urls, sample_dids, DIDs, URLs/domains, quoted URIs, PDS hosts, rkeys, sample arrays, table names, SQL/query text, credentials, or exception messages.
