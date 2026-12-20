# Quote Post Overdispersion Sidecar

Last verified: 2026-12-20

## Purpose

Detects anomalous quote-post concentration targeting specific posts using dispersion-aware statistical tests and false-discovery-rate control. Reads from `osprey_execution_results`, writes scored results to `quote_overdispersion_results` with volume and density anomaly scores.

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

- **Input:** `osprey_execution_results` (posts with embedded quote-post URIs, filtered to `Collection = 'app.bsky.feed.post'` and `OperationKind = 'create'`)
- **Output:** `quote_overdispersion_results` (scored quoted URIs per time bucket with volume and density anomaly scores, q-values, and diagnostic columns)
- **Dependencies:** ClickHouse (`clickhouse-connect`) for data; `scipy` for the NB/Poisson/beta-binomial/binomial distributions in `counts.py` and `density.py`. No imports from osprey_worker or other sidecars.

## Methodology

### Volume Testing
- **Baseline:** Median daily quote count (rolling 7-day window, densified with zeros)
- **Test:** Negative binomial with method-of-moments dispersion factor; Poisson when variance ≤ mean
- **Dispersion factor:** phi = rolling_volume_variance / rolling_volume_mean, the variance-to-mean ratio (phi = 1 under Poisson). When phi > 1, the NB test runs with mean = rolling_volume_median and variance = phi × rolling_volume_median. When phi <= 1, or the rolling mean or median is missing, variance is unset and the test falls back to Poisson. The population baseline instead uses the precomputed cross-sectional dispersion (varPop/avg clamped at 20.0) times the population median.
- **Known limitations of the dispersion factor:** phi is a method-of-moments estimate from a small rolling sample of daily buckets, so it is noisy and one burst day moves it. The ratio comes from the mean but is scaled onto the median, so the constructed variance matches the observed rolling variance only when mean = median; under right-skewed counts (median < mean) it is smaller. These properties describe the estimator's construction. No detection-performance benefit of the mean-to-median scaling has been measured.
- **One-sided:** Upper tail (high volume anomaly)

### Density Testing
- **Baseline:** Mean sharer density within entity baseline (0–1 range), or population median
- **Test:** Beta-binomial with method-of-moments α/β; binomial when variance exceeds ceiling
- **One-sided:** Upper tail (high concentration anomaly)
- **Known approximation:** First share is always unique (dependent event); model treats all sharers as independent

### Baseline Selection
- **Entity baseline:** Used when at least `QUOTE_OVERDISPERSION_COLD_START_MIN_DAYS` days of rolling data exist (default 1) AND rolling median volume > 0 AND rolling mean density > 0
- **Population baseline:** Used when entity baseline unavailable; computed cross-sectionally over all scored quoted posts today (median observed volume, cross-sectional dispersion clamped at 20.0, cross-sectional density variance)
- **Fallback:** Returns zero baseline (p-value = 1.0 for all tests)

### FDR Control
- **Two-pass per cycle:** Score all rows with raw p-values, then adjust volume and density separately via Benjamini–Hochberg
- **Per-signal decision:** Anomaly when volume q-value < 0.05 OR density q-value < 0.05
- **Granularity separation:** Daily and hourly cycles run independently; each produces a separate BH family
- **Population scope:** Cross-sectional stats computed over all scored quoted posts today (≥ 3 unique sharers, total_shares > 0)

### Baseline Densification
- **Dense grid:** All (quoted_uri, day) pairs from first-seen through today, with zero volume/NULL density for inactive days
- **min_sharers isolation:** Applied only to today's scored rows (the final WHERE clause), not to historical baseline construction
- **Rolling window:** 7 preceding daily buckets for the entity lookback; the hourly lookback uses `QUOTE_OVERDISPERSION_BASELINE_DAYS` (default 7) preceding same-hour-of-day buckets, partitioned by `quoted_uri` and hour-of-day
- **Window sampling:** arraySlice caps samples at up to 5 user DIDs per (quoted_uri, bucket); `groupArray` does not order rows before slicing, so the samples are not deterministic

## Output Columns

Scored results include volume and density p-values, q-values, and four diagnostic columns for post-deploy calibration:
- `rolling_volume_median`, `rolling_volume_variance`: Median volume and variance from entity baseline
- `rolling_density_mean`, `rolling_density_variance`: Mean and variance of sharer density from entity baseline

These columns support recomputing the density test's beta-binomial parameters (method-of-moments α/β from the stored rolling density mean and variance) and the volume test's expected count (the stored median) without re-fetching baselines. The volume dispersion factor cannot be recomputed from stored columns alone: it is `rolling_volume_variance / rolling_volume_mean`, and `rolling_volume_mean` is computed in the baseline query but is not persisted.

## Commands

- `cd quote_overdispersion && uv run pytest` — Run tests
- `cd quote_overdispersion && uv run ty check` — Type check
- `docker compose up quote-overdispersion` — Run via compose from the `skywatch-osprey` deployment repo (its `docker-compose.yaml` defines this service, builds it from `sidecars/quote_overdispersion`, and sets its environment inline)


## OpenTelemetry

`telemetry.py` is imperative shell. Functional core modules must not import OpenTelemetry; keep OTel setup and span/metric helpers in `telemetry.py` and orchestration calls in `main.py`.

Allowed dimensions are fixed stage names, coarse counts, booleans, granularity where applicable, `window_days` where applicable, and `error.type`. Do not emit high-cardinality or sensitive values, including quoted_uri, sample_dids, DIDs, URLs/domains, quoted URIs, PDS hosts, rkeys, sample arrays, table names, SQL/query text, credentials, or exception messages.
