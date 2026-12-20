# Post-Deploy Calibration Playbook

## Purpose

This playbook validates flag rates and baseline health immediately after deploying the statistical methodology to production. It is not intended for execution during development; instead, run these queries in your ClickHouse environment once all sidecars have populated results for at least one full cycle.

**How to read this playbook:**

- All SQL in this document targets **ClickHouse**. `EXPLAIN QUERY PLAN` (SQLite) is not available; use `EXPLAIN SELECT ...` or `EXPLAIN PIPELINE SELECT ...` to inspect query plans.
- **First cycle vs. mature baselines:** During the first cycle, entity baselines have not accumulated, so population fallback dominates and flag rates deviate sharply from steady state. Expectations phrased as "after N days" describe *mature* operation and should not be applied to first-cycle rows as pass/fail gates.
- **Row-level, not unique-entity:** These queries count scored rows per run. A rate like `flag_rate_pct` is a row rate across run timestamps; if a sidecar runs more than once per day, a date bucket mixes runs and re-counts the same entities. Use `uniqExact(<entity column>)` where an entity column exists (e.g., `pds_host` in `pds_signup_anomalies`) for unique-entity views.
- **Provisional ranges:** Numeric "healthy range" values throughout are unsourced operational starting points, not verified thresholds established by tests or documented empirical evaluation. Treat them as hypotheses to validate against your deployment, and investigate rather than automatically re-tune when a diagnostic has too few rows to be meaningful.
- **Proxy diagnostics:** Some stored columns cannot reconstruct the analyzer's exact internal decisions (noted per query). Such queries are directional diagnostics only.

**Key context:**
- Threshold env vars (e.g., `SIGNUP_ANOMALY_DAILY_P_THRESHOLD`) are **FDR targets**, not raw p-value cutoffs. See the "q-value vs p-value" section below.
- `is_anomaly` decisions use q-values (Benjamini–Hochberg adjusted p-values), which are monotone non-decreasing and conservative on discrete p-values.
- Baseline health depends on sufficient historical data (rolling medians over 7–14 days); new entities or sparse days will trigger cold-start fallback to population medians.

---

## Understanding q-values vs p-values

**p-value:** raw probability under the null hypothesis, computed per row.

**q-value:** adjusted p-value via Benjamini–Hochberg FDR control. BH is applied per family: signup adjusts per cycle and granularity; the URL and quote overdispersion sidecars adjust volume and density in **separate families** per granularity. When you set `SIGNUP_ANOMALY_DAILY_P_THRESHOLD=0.05`, the code interprets this as "achieve 5% FDR among flagged rows" — i.e., q-value < 0.05 is required (but not always sufficient) for an anomaly. The env var name uses "p" for historical reasons but the semantics are now q-value thresholds.

**Flag rules add detector-specific logic on top of the q cutoff:**
- Signup additionally requires `observed_count > 0` (rows with zero observed signups are never flagged), and applies the **daily** threshold to all daily rows *and* to hourly rows whose baseline source is `population`.
- URL and quote overdispersion set `is_anomaly` when **either** the volume **or** the density q-value crosses its threshold (OR of signals).

**During validation:** Comparing raw p-value flag counts against q-value flag counts is a diagnostic, not an expected relationship. BH-adjusted q counts are not interchangeable with raw p counts — they depend on family size and the sorted p distribution, so a difference does not by itself indicate over-correction. If the counts differ materially, first verify the batch contained enough rows for BH adjustment to act, then inspect the family definition for that granularity.

---

## Signup Anomaly Detector

### Table: `pds_signup_anomalies`

Validates flag rates and baseline composition for PDS signup count anomalies.

#### Query 1: Daily flag rate over time

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    count() as total_rows,
    countIf(is_anomaly = 1) as flagged,
    ROUND(countIf(is_anomaly = 1) / count() * 100, 2) as flag_rate_pct,
    uniqExact(pds_host) as unique_hosts
FROM pds_signup_anomalies
GROUP BY run_date, granularity
ORDER BY run_date DESC, granularity
LIMIT 100;
```

Note `total_rows` counts every scored row across all runs falling in that date bucket; `unique_hosts` is the distinct-host view. If your deployment runs the sidecar more than once per day, split runs (e.g., group by `toStartOfHour(run_timestamp)` or add `run_timestamp` to the grouping) before comparing day over day.

**Healthy ranges (provisional):**
- Flag rate in low single digits (1–5%) for the null population.
- An FDR target T bounds the expected proportion of false positives **among flagged rows** — it does not determine how many rows are flagged, nor the flag rate. The observed rate depends on signal prevalence, family size, and the p-value distribution; no formula predicts an expected flag count, so judge the rate empirically against your own deployment's history.
- Flag rate should stabilize after 3–5 days of history. High volatility in the first week is expected cold-start behaviour, not by itself evidence of miscalibration — judge stabilization only on mature (post–first-cycle) rows.

#### Query 2: q-value distribution

```sql
SELECT
    granularity,
    countIf(q_value < 0.01) as flag_q_lt_001,
    countIf(q_value < 0.05) as flag_q_lt_005,
    countIf(q_value < 0.1) as flag_q_lt_01,
    countIf(q_value >= 0.1) as not_flagged,
    count() as total
FROM pds_signup_anomalies
WHERE toDate(run_timestamp) = today()
GROUP BY granularity
ORDER BY granularity;
```

**Healthy ranges (provisional):**
- q-values should span a wide range. Saturation at 1.0 usually reflects p-values near 1 (e.g., baselines matching observations), but saturation alone does not prove baselines are failing — inspect `expected_lambda`, baseline source mix, and family sizes before concluding.
- If using FDR target = 0.05, the bulk of flagged rows should cluster below 0.05; rows above 0.05 are tolerated but should be rare.

#### Query 3: Baseline source distribution

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    baseline_source,
    count() as rows,
    ROUND(count() / sum(count()) OVER (PARTITION BY toDate(run_timestamp), granularity) * 100, 1) as pct_of_batch
FROM pds_signup_anomalies
WHERE toDate(run_timestamp) >= today() - 7
GROUP BY run_date, granularity, baseline_source
ORDER BY run_date DESC, granularity, pct_of_batch DESC;
```

`baseline_source` is `Enum8('entity' = 1, 'population' = 2)` — there is no `zero_baseline` value. Zero-expected baselines are rows where the population median itself is zero (`expected_lambda = 0` with `baseline_source = 'population'`); identify them via `expected_lambda`, not the source enum. The analyzer cannot engage the NB branch for those rows (it requires `expected_lambda > 0`) and never flags rows with `observed_count = 0`.

**Healthy ranges (provisional):**
- Entity baseline should dominate (70–90%+) once baselines are mature — after the first 3–5 days *of accumulated history*. During the first cycle, population dominance is normal cold-start behaviour.
- Population baseline share should fall as rolling medians stabilize; persistent >30% population rows after a week of mature history suggests entities have sparse, irregular history.
- Rows with `expected_lambda = 0` should be rare (<5%, provisional).

#### Query 4: Dispersion factor distribution (φ diagnostic, entity rows)

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    countIf(baseline_source = 'entity' AND dispersion_index > 1.0) as entity_phi_above_1,
    countIf(baseline_source = 'entity' AND (dispersion_index <= 1.0 OR dispersion_index IS NULL)) as entity_phi_not_above_1,
    countIf(baseline_source = 'entity') as entity_rows,
    countIf(baseline_source = 'population') as population_rows,
    ROUND(countIf(baseline_source = 'entity' AND dispersion_index > 1.0) / nullIf(countIf(baseline_source = 'entity'), 0) * 100, 1) as entity_phi_above_1_pct
FROM pds_signup_anomalies
WHERE toDate(run_timestamp) >= today() - 7
GROUP BY run_date, granularity
ORDER BY run_date DESC, granularity;
```

**Which φ the analyzer uses:** `determine_dispersion()` uses the stored entity `dispersion_index` (rolling variance / rolling mean, NULL when the rolling mean is zero or missing) only when the row has ≥ `cold_start_min_days` of history; otherwise — cold-start rows, and entity rows with NULL φ — it uses `population_dispersion_index`, which is computed at query time and **not persisted**, so it cannot be inspected from stored rows.

Consequently, `dispersion_index > 1` over **all** rows is a bidirectional proxy, not an upper bound: a cold-start row with stored entity φ > 1 can still run Poisson (the population φ ≤ 1 was used instead — overcount), and a row with NULL stored φ can run NB via population φ > 1 (undercount). This query therefore restricts to `baseline_source = 'entity'` rows, where the stored φ is normally the one the analyzer uses (entity source implies `expected_lambda > 0`, the other NB condition). Residual ambiguity: an entity row with `dispersion_index IS NULL` still falls through to the unpersisted population φ and may actually run NB, yet is counted in `entity_phi_not_above_1`. Treat the result as a diagnostic, not an exact branch label.

**Healthy ranges (provisional):**
- Entity rows with φ > 1 on roughly 20–60% of mature entity rows.
- If engagement is ~0%, variance plumbing is broken — check that rolling variance is being computed correctly.
- If engagement is near 100%, baselines are noisier than expected (high variance relative to mean); either the baseline window is too short or the signal includes genuine spikes in non-anomalous accounts.

### Tuning Levers

- **FDR target (env var `SIGNUP_ANOMALY_DAILY_P_THRESHOLD`, `SIGNUP_ANOMALY_HOURLY_P_THRESHOLD`):** Controls q-value cutoff. Defaults 0.01 (daily) and 0.05 (hourly). Lower → stricter, fewer flags. Typical range: 0.01–0.1. Note: `score_rows` applies the **daily** threshold to all daily rows *and* to hourly rows whose baseline source is `population`; the hourly threshold governs only entity-baseline hourly rows.
- **Baseline days (`SIGNUP_ANOMALY_BASELINE_DAYS`):** Default 7; controls rolling window for median/variance. Shorter windows → thinner hour-of-day bins (at default 7, hourly matching uses ~7 same-hour observations from the past 7 days). Increase to 14 for more stable baselines; decrease to 3 for faster response to emerging behaviour.
- **Min sharers:** Not applicable to signup (per-host counts, no sharer dimension).
- **Cold-start threshold (`SIGNUP_ANOMALY_COLD_START_MIN_DAYS`):** Default 3; when entity has <3 days of history, population median is used instead. Increase to 7 for more conservative fallback; decrease to 1 for faster entity bootstrap.

### Escalation

If flag rate is anomalously high (>10%, provisional) or distribution is severely skewed:
1. Check that dense-baseline queries in `queries.py` are returning expected medians by running them manually with ClickHouse plan inspection (e.g., `EXPLAIN SELECT ...` to view the plan, or `EXPLAIN PIPELINE SELECT ...` to view the execution pipeline) before executing the full scan.
2. Compare raw p-value flag counts (from the same day, filtering `p_value < threshold`) against q-value flag counts as a diagnostic; account for family size before interpreting a difference as BH over-correction.
3. Verify that `pds_signup_anomalies` table exists and has the `q_value` column (schema-migration check).

---

## URL Overdispersion Detector

### Table: `url_overdispersion_results`

Validates flag rates, baseline health, and volume-vs-density attribution for domain sharing anomalies.

#### Query 1: Daily flag rate over time

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    count() as total_rows,
    countIf(is_anomaly = 1) as flagged,
    ROUND(countIf(is_anomaly = 1) / count() * 100, 2) as flag_rate_pct
FROM url_overdispersion_results
WHERE toDate(run_timestamp) >= today() - 7
GROUP BY run_date, granularity
ORDER BY run_date DESC, granularity
LIMIT 50;
```

Rates here are row-level across runs in the date window (see "Row-level, not unique-entity" in the Purpose section).

**Healthy ranges (provisional):**
- Flag rate 1–5% in mature steady state; first-cycle rows will deviate.
- Both daily and hourly granularities are independently calibrated (separate FDR families); expect similar or slightly higher hourly rates due to tighter windows.

#### Query 2: q-value distribution (volume and density separate)

```sql
SELECT
    granularity,
    'volume' as signal,
    countIf(volume_q_value < 0.01) as q_lt_001,
    countIf(volume_q_value < 0.05) as q_lt_005,
    countIf(volume_q_value >= 0.05) as q_ge_005,
    count() as total
FROM url_overdispersion_results
WHERE toDate(run_timestamp) = today()
GROUP BY granularity
UNION ALL
SELECT
    granularity,
    'density' as signal,
    countIf(density_q_value < 0.01) as q_lt_001,
    countIf(density_q_value < 0.05) as q_lt_005,
    countIf(density_q_value >= 0.05) as q_ge_005,
    count() as total
FROM url_overdispersion_results
WHERE toDate(run_timestamp) = today()
GROUP BY granularity
ORDER BY granularity, signal;
```

**Healthy ranges (provisional):**
- Both volume and density q-values should have independent spread. If one is consistently all 1.0, that signal's baseline *may* be missing — treat as a hypothesis and check the population fallback logic and the corresponding rolling/population fields before concluding.

#### Query 3: Baseline source distribution

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    baseline_source,
    count() as rows,
    ROUND(count() / sum(count()) OVER (PARTITION BY toDate(run_timestamp), granularity) * 100, 1) as pct_of_batch
FROM url_overdispersion_results
WHERE toDate(run_timestamp) >= today() - 7
GROUP BY run_date, granularity, baseline_source
ORDER BY run_date DESC, granularity, pct_of_batch DESC;
```

**Healthy ranges (provisional):**
- Entity baseline 70–90%+ after 3–5 days of mature history.
- Population baseline share should decline; persistent >30% after one week of mature history indicates many domains lack rolling density measurements.

#### Query 4: Volume variance vs. median (proxy diagnostic)

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    countIf(rolling_volume_variance > rolling_volume_median) as variance_gt_median,
    count() - countIf(rolling_volume_variance > rolling_volume_median) as median_ge_variance,
    count() as total,
    ROUND(countIf(rolling_volume_variance > rolling_volume_median) / count() * 100, 1) as variance_gt_median_pct
FROM url_overdispersion_results
WHERE toDate(run_timestamp) >= today() - 7 AND rolling_volume_variance IS NOT NULL
GROUP BY run_date, granularity
ORDER BY run_date DESC, granularity;
```

**This query does not reproduce the analyzer's NB branch decision.** The analyzer engages the NB branch when φ = `rolling_volume_variance / rolling_volume_mean` > 1 (entity source) or when `population_volume_dispersion` > 1 (population source), and it then uses φ × median as the test variance. `rolling_volume_mean` is **not persisted** in this table (only `rolling_volume_median` and `rolling_volume_variance` are), so the exact branch cannot be reconstructed from stored rows. The comparison with the median is only a descriptive proxy, not a bound on branch frequency: the analyzer may use a population dispersion instead of the entity's rolling statistics. Investigate unexpected results against the baseline inputs and analyzer logic rather than inferring branch frequency from this query.

**Healthy ranges (provisional, and proxy-biased):**
- The exact NB engagement share is not measurable from stored rows; do not enforce a numeric band against this query. Treat an extreme result (near 0% or near 100%) as a prompt to investigate variance plumbing, not as a gate.

#### Query 5: Volume vs. density anomaly attribution

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    countIf(volume_q_value < 0.05) as volume_flagged,
    countIf(density_q_value < 0.05) as density_flagged,
    countIf(is_anomaly = 1) as total_flagged,
    count() as total,
    ROUND(countIf(volume_q_value < 0.05) / nullIf(countIf(is_anomaly = 1), 0) * 100, 1) as pct_volume_in_flags
FROM url_overdispersion_results
WHERE toDate(run_timestamp) >= today() - 7 AND is_anomaly = 1
GROUP BY run_date, granularity
ORDER BY run_date DESC, granularity;
```

The `WHERE is_anomaly = 1` filter restricts all counts to flagged rows, and the two signal counts **overlap**: a row can cross both thresholds and is counted in both `volume_flagged` and `density_flagged`, so their sum can exceed `total_flagged`. These are overlapping attribution counts, not a partition of flags.

**Healthy ranges (provisional):**
- Both volume and density should contribute to flagged anomalies; neither should completely dominate.
- If volume dominates >90% of flags, treat it as an investigation prompt, not a diagnosis — this query cannot say why. Plausible directions: the density signal rarely crosses its threshold (e.g., a high density-baseline variance absorbing small concentration swings — note a *low* density-baseline variance would produce *more* density flags, the opposite pattern), or the volume baseline is unusually tight and flags more readily. Check `density_q_value` spread (Query 2) and the stored density baselines before attributing.

### Tuning Levers

- **FDR targets (`URL_OVERDISPERSION_VOLUME_P_THRESHOLD`, `URL_OVERDISPERSION_DENSITY_P_THRESHOLD`):** Defaults 0.05. BH-FDR at 0.05 allows ~5% false discovery rate, which should bring flag rates toward the provisional 1–5% range. The previous default of 0.01 was too conservative, producing 0.2–0.3% flag rates. Independent control over volume and density strictness.
- **Baseline days (`URL_OVERDISPERSION_BASELINE_DAYS`):** Default 14 for URL (longer than signup due to sparser domain-specific events). Increase to 21 for volatile domains; decrease to 7 for faster response.
- **Min sharers (`URL_OVERDISPERSION_MIN_SHARERS`):** Default 3. It scopes domain **selection**, not baselines: the SQL admits a domain to scoring only if the **current bucket** has ≥ `min_sharers` unique sharers (`scored_entities`), and it does **not** filter historical buckets — a selected domain's full history from its first seen day feeds the rolling baselines regardless of per-day sharer counts. Consequences: lowering it from 3 to 2 broadens today's scored set (possibly with noisier baselines); raising it removes below-bar domains from scoring entirely (no rows and no baseline contribution for them) without rewriting baselines built while they qualified. If flag rates remain below target after the FDR threshold change, consider reducing `min_sharers` as a secondary lever.
- **Cold-start threshold (`URL_OVERDISPERSION_COLD_START_MIN_DAYS`):** Default 3.

### Escalation

1. Check ClickHouse baseline queries with `EXPLAIN` for plan and scan volume.
2. If volume and density q-values are both all 1.0: rolling statistics may not be computed. Verify that `rolling_volume_median`, `rolling_volume_variance`, `rolling_density_mean`, `rolling_density_variance` are populated — absence is strong evidence; presence alone does not confirm correct values.
3. If density flags are absent but volume spikes occur: re-check density baseline calculation (mean and variance of sharer density per domain per day).

---

## Quote Post Overdispersion Detector

### Table: `quote_overdispersion_results`

Validates flag rates and baseline health for quoted-post concentration anomalies.

#### Query 1: Daily flag rate over time

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    count() as total_rows,
    countIf(is_anomaly = 1) as flagged,
    ROUND(countIf(is_anomaly = 1) / count() * 100, 2) as flag_rate_pct
FROM quote_overdispersion_results
WHERE toDate(run_timestamp) >= today() - 7
GROUP BY run_date, granularity
ORDER BY run_date DESC, granularity
LIMIT 50;
```

**Healthy ranges (provisional):**
- Flag rate 1–5%, similar to URL overdispersion (provisional).
- Quote posts have shorter lifespans than static URLs, so population fallback is expected to dominate even after several days (design expectation, provisional range).

#### Query 2: q-value distribution

```sql
SELECT
    granularity,
    'volume' as signal,
    countIf(volume_q_value < 0.01) as q_lt_001,
    countIf(volume_q_value < 0.05) as q_lt_005,
    countIf(volume_q_value >= 0.05) as q_ge_005,
    count() as total
FROM quote_overdispersion_results
WHERE toDate(run_timestamp) = today()
GROUP BY granularity
UNION ALL
SELECT
    granularity,
    'density' as signal,
    countIf(density_q_value < 0.01) as q_lt_001,
    countIf(density_q_value < 0.05) as q_lt_005,
    countIf(density_q_value >= 0.05) as q_ge_005,
    count() as total
FROM quote_overdispersion_results
WHERE toDate(run_timestamp) = today()
GROUP BY granularity
ORDER BY granularity, signal;
```

**Healthy ranges (provisional):**
- Similar to URL overdispersion; quoted URIs have shorter observation windows, so cluster dynamics differ.

#### Query 3: Baseline source and short-lived entity effect

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    baseline_source,
    count() as rows,
    ROUND(count() / sum(count()) OVER (PARTITION BY toDate(run_timestamp), granularity) * 100, 1) as pct_of_batch
FROM quote_overdispersion_results
WHERE toDate(run_timestamp) >= today() - 7
GROUP BY run_date, granularity, baseline_source
ORDER BY run_date DESC, granularity, pct_of_batch DESC;
```

**Healthy ranges (provisional, design expectation):**
- Population baseline may be 50–70%+ even after multiple days (expected for short-lived entities). This is normal — do not apply the signup/URL entity-dominance gate here.
- Quote overdispersion uses shorter baseline windows than URL overdispersion (7-day lookback, 1-day cold start) because quoted posts are short-lived. Entity baseline rates should be higher than with the previous 14-day/3-day defaults, but population baseline dominance remains expected.
- Population baseline should be **stable** across days (not volatile). The population baseline is computed cross-sectionally from all scored quoted posts today (median observed volume, cross-sectional dispersion clamped at 20.0), so day-to-day swings should be modest. If population baseline percentage swings ±20%+ day-to-day, investigate sample size.
- If entity baseline approaches 70%+ after 3 days, quoted posts are being tracked longer than design expectation; verify that the age-out logic in the query is working.
- "All entities today" means all *scored* quoted posts meeting the query's eligibility conditions (embed-record URI present, `total_shares > 0` for the population stats) — not every quoted URI on the network.

#### Query 4: Volume variance vs. median (proxy diagnostic)

```sql
SELECT
    toDate(run_timestamp) as run_date,
    granularity,
    countIf(rolling_volume_variance > rolling_volume_median) as variance_gt_median,
    count() - countIf(rolling_volume_variance > rolling_volume_median) as median_ge_variance,
    count() as total,
    ROUND(countIf(rolling_volume_variance > rolling_volume_median) / count() * 100, 1) as variance_gt_median_pct
FROM quote_overdispersion_results
WHERE toDate(run_timestamp) >= today() - 7 AND rolling_volume_variance IS NOT NULL
GROUP BY run_date, granularity
ORDER BY run_date DESC, granularity;
```

As with the URL detector, this is a **proxy** that does not reproduce the analyzer's NB branch decision: the analyzer uses φ = `rolling_volume_variance / rolling_volume_mean` > 1 (or `population_volume_dispersion` > 1), and `rolling_volume_mean` is not persisted, so the exact branch cannot be reconstructed from stored rows. Treat the result as directional only.

**Healthy ranges (provisional, and proxy-biased):**
- Do not enforce a numeric band against this proxy; investigate extremes instead.

### Tuning Levers

- **FDR targets (`QUOTE_OVERDISPERSION_VOLUME_P_THRESHOLD`, `QUOTE_OVERDISPERSION_DENSITY_P_THRESHOLD`):** Defaults 0.05. Matches URL overdispersion. The previous 0.01 default caused flag rate volatility (0–15%) because the hypersensitive threshold amplified day-to-day shifts in the population baseline median.
- **Baseline days (`QUOTE_OVERDISPERSION_BASELINE_DAYS`):** Default 7. Shorter than URL overdispersion (14) because quoted posts are short-lived — most don't survive 3 days. A 7-day lookback allows entity baselines for any URI quoted on consecutive days.
- **Min sharers (`QUOTE_OVERDISPERSION_MIN_SHARERS`):** Default 3 (same rationale as URL).
- **Cold-start threshold (`QUOTE_OVERDISPERSION_COLD_START_MIN_DAYS`):** Default 1. Lower than URL overdispersion (3) because a 1-day baseline is weak but better than population fallback for volatility reduction. A quoted URI quoted on two consecutive days qualifies for an entity baseline. Note: this threshold is used by `analyzer.py`'s `determine_baseline()` in Python; it is no longer interpolated into the SQL population_stats query.
- **Population baseline computation:** Cross-sectional — computed from `median(total_shares)` and `varPop(sharer_density)` over all scored entities with `total_shares > 0` today. Dispersion factor φ = `least(varPop(total_shares) / avg(total_shares), 20.0)` — clamped at 20.0 to prevent extreme long-tail inflation. This replaced the previous approach of computing population stats from rolling-baseline history of the few entities with multi-day history, which was structurally broken for ephemeral content.

### Escalation

Same as URL overdispersion. Additionally, if population fallback dominates:
1. Verify that quoted posts are being tracked correctly (check `PostEmbedRecordUri` / `PostEmbedRecordWithMediaUri` coalescing in `quote_overdispersion/src/quote_overdispersion/queries.py`).
2. Quoted posts typically have short observation windows; high population baseline is expected and not a failure mode.
3. Population baseline dominance is expected for quote posts (provisional 50–70%+) but should be **stable** across days. The population baseline is now computed cross-sectionally from all active entities today (median observed volume, clamped dispersion), providing a large and representative sample. If the population baseline percentage or flag rate swings ±20%+ day-to-day, check that batch sizes are ≥ 50 entities (small batches cause unstable medians).

---

## Account Entropy Detector

### Table: `account_entropy_results`

Validates bot-like flag rates and entropy signal distributions.

#### Query 1: Bot-like flag rate over time

```sql
SELECT
    toDate(run_timestamp) as run_date,
    count() as total_accounts,
    countIf(is_bot_like = 1) as bot_flagged,
    ROUND(countIf(is_bot_like = 1) / count() * 100, 2) as bot_rate_pct
FROM account_entropy_results
WHERE toDate(run_timestamp) >= today() - 7
GROUP BY run_date
ORDER BY run_date DESC
LIMIT 30;
```

**Healthy ranges (provisional):**
- Bot-like rate 0.5–2% for a healthy Bluesky population.
- Rate should be stable across days; sudden spikes suggest a cohort of new accounts or a legitimate automation wave.

#### Query 2: Entropy signal joint distribution

```sql
SELECT
    COUNT() as count,
    ROUND(hourly_entropy_norm, 1) as hourly_norm,
    ROUND(interval_entropy_norm, 1) as interval_norm,
    ROUND(interval_cv, 1) as cv_bucket
FROM account_entropy_results
WHERE toDate(run_timestamp) = today()
GROUP BY hourly_norm, interval_norm, cv_bucket
ORDER BY count DESC
LIMIT 20;
```

**Healthy ranges (provisional):**
- Normalized entropies should span much of [0, 1] (diverse posting patterns across accounts).
- CV should range from 0.0 (metronomic) to >1.0 (highly variable inter-post intervals).
- Saturation at extremes (many accounts at 0.0 or 1.0 on multiple axes) suggests thresholds may be miscalibrated.

#### Query 3: Flag attribution (which secondary signal drives bot-like)

`is_bot_like` requires `hourly_flag = 1` **and** (`interval_flag = 1` **or** `cv_flag = 1`), so the hourly entropy is a **gate**, not an independent trigger. Among bot-like rows, the (interval_flag, cv_flag) pair has three possible non-zero combinations, which partition all bot-like rows:

```sql
SELECT
    countIf(is_bot_like = 1 AND hourly_flag = 1 AND interval_flag = 1 AND cv_flag = 0) AS interval_driven,
    countIf(is_bot_like = 1 AND hourly_flag = 1 AND interval_flag = 0 AND cv_flag = 1) AS cv_driven,
    countIf(is_bot_like = 1 AND hourly_flag = 1 AND interval_flag = 1 AND cv_flag = 1) AS both_interval_and_cv,
    countIf(is_bot_like = 1 AND hourly_flag = 1 AND interval_flag = 0 AND cv_flag = 0) AS hourly_only_invariant,
    countIf(is_bot_like = 1) AS total_bot_like,
    countIf(hourly_flag = 1) AS hourly_flagged_total
FROM account_entropy_results
WHERE toDate(run_timestamp) = today();
```

- `interval_driven`, `cv_driven`, and `both_interval_and_cv` are mutually exclusive and exhaustive over bot-like rows; percentages should use `total_bot_like` as the denominator.
- `hourly_only_invariant` (hourly gate without either secondary signal) is **structurally zero** — it is an invariant check, not an expected category. If it is ever non-zero, the conjunction logic is broken.
- The `hourly_flagged_total` column shows how many accounts pass the hourly gate regardless of bot-like status. A large gap between `hourly_flagged_total` and `total_bot_like` is expected (most high-entropy accounts are human). If `hourly_flagged_total` itself is very high (>10% of scored accounts, provisional), the hourly threshold (0.85) may be too permissive for low-N accounts where `log2(min(N, 24))` normalization inflates scores.

**Note on attribution:** When decomposing flag attribution, use the full mutually exclusive predicates above rather than a bare `is_bot_like = 1 AND hourly_flag = 1` filter — `is_bot_like` already implies `hourly_flag = 1`, so that filter just counts all bot-like rows. All bot-like rows are hourly-driven by construction; the secondary signals explain *what additionally* triggers them.

### Tuning Levers

- **Hourly entropy threshold (`ACCOUNT_ENTROPY_HOURLY_NORM_THRESHOLD`):** Default 0.85 (normalized). Flags when normalized hourly entropy ≥ threshold — uniform posting spread across hours is the bot-like signal. Raising to 0.90 flags fewer accounts (only near-uniform hourly spread); lowering to 0.75 flags more (moderately diverse patterns also cross the gate).
- **Interval entropy threshold (`ACCOUNT_ENTROPY_INTERVAL_NORM_THRESHOLD`):** Default 0.53 (normalized). Flags when normalized interval entropy ≤ threshold — low interval entropy (regular, metronomic timing) is the bot-like signal. Lowering to 0.40 flags fewer accounts (only near-metronomic timing); raising it (e.g., to 0.65) flags more (moderately regular timing also qualifies).
- **Coefficient-of-variation threshold (`ACCOUNT_ENTROPY_CV_THRESHOLD`):** Default 0.5. Flags when `interval_cv` ≤ threshold — low CV (regular cadence) is the bot-like signal. Lowering to 0.3 restricts flags to near-metronomic cadence (fewer flags); raising to 0.7 also flags moderately variable cadence (more flags, and more false positives on irregular humans).
- **Min posts (`ACCOUNT_ENTROPY_MIN_POSTS`):** Default 10; accounts with <10 posts are not scored. Increase to 50 for more stable estimates; decrease to 5 for broader coverage at lower confidence.

### Escalation

If bot-like rate is unexpectedly high (>5%, provisional):
1. Decompose by signal (Query 3) to identify the dominant driver, using `total_bot_like` as the denominator.
2. Check that entropies are normalized correctly. The 0–log₂24 ≈ 4.58-bit bound applies to the **24-bin hourly** entropy; the **interval** entropy is normalized against the configured interval-bin count (`len(interval_bin_edges) + 1`), so its raw-bit maximum differs. Compare the `*_norm` columns, not raw bits.
3. Verify Miller–Madow correction is applied: `hourly_entropy_norm` should incorporate `(K_occupied − 1) / (2 * N * ln 2)` bias term (where N is post count), then be divided by the achievable maximum `log2(min(N, 24))`.
4. If attribution shows a single signal dominating, investigate whether that signal's threshold is too permissive. Threshold tuning should follow accurate attribution data from Query 3, not precede it.

---

## URL Co-Sharing Clusters

### Table: `url_cosharing_clusters` and `url_cosharing_runs`

Validates cluster granularity, network health, and dismantling pipeline execution via run metadata.

Background: the pipeline builds a TF-IDF **cosine-similarity** network (edges ≥ `URL_COSHARING_EDGE_EPSILON`), runs density-based dismantling to isolate a precision-first core, then runs Leiden CPM **on the dismantled core** over cosine-similarity weights (not Newman weights; cosine weights are ≤ 1 per edge).

#### Query 1: Cluster count and size distribution

```sql
SELECT
    run_date,
    count() as cluster_count,
    countIf(member_count >= 2 AND member_count <= 5) as tiny_count,
    countIf(member_count >= 6 AND member_count <= 20) as small_count,
    countIf(member_count >= 21 AND member_count <= 100) as medium_count,
    countIf(member_count >= 101) as large_count,
    ROUND(countIf(member_count >= 2 AND member_count <= 5) / nullIf(count(), 0) * 100, 1) as tiny_pct,
    ROUND(countIf(member_count >= 101) / nullIf(count(), 0) * 100, 1) as large_pct,
    MIN(member_count) as min_size,
    MAX(member_count) as max_size,
    ROUND(AVG(member_count), 1) as avg_size
FROM url_cosharing_clusters
WHERE run_date >= today() - 7
GROUP BY run_date
ORDER BY run_date DESC;
```

The `*_count` columns are raw counts; the `*_pct` columns are percentages of `cluster_count` (guarded with `nullIf`).

**Healthy ranges (provisional):**
- Tiny/small clusters (2–20 members) should dominate (60–80% of clusters).
- Density-based dismantling (precision-first pipeline) flags far fewer accounts than Leiden-over-everything: expect smaller, more focused clusters and lower overall cluster counts compared to prior methodology.
- Large clusters (>100 members) should be rare (<5%); if frequent, CPM resolution is too low.
- Avg size 3–10 accounts per cluster indicates appropriate granularity for coordinated behaviour.

#### Query 2: Total weight sanity (raw co-share magnitude per cluster)

```sql
SELECT
    run_date,
    ROUND(AVG(total_weight), 1) as avg_total_weight,
    ROUND(quantile(0.5)(total_weight), 1) as p50_total_weight,
    ROUND(quantile(0.95)(total_weight), 1) as p95_total_weight,
    MAX(total_weight) as max_total_weight
FROM url_cosharing_clusters
WHERE run_date >= today() - 7
GROUP BY run_date
ORDER BY run_date DESC;
```

`total_weight` is the **raw co-share magnitude**: Σ over cluster URLs of C(sharing members, 2). Clustering edge weights are cosine similarities, so `total_weight` is a raw magnitude, not a sum of the similarity weights used for community detection.

**Healthy ranges (provisional):**
- Avg total_weight 2–10 co-shares.
- P95 10–50 co-shares; extreme clusters indicate strong coordination.
- If avg < 2, clusters are too granular; if avg > 50, resolution is too low or thresholds need tightening.

#### Query 3: Evolution-type mix (birth/continuation/merge/split — no deaths stored)

```sql
SELECT
    run_date,
    evolution_type,
    count() as event_count,
    ROUND(count() / sum(count()) OVER (PARTITION BY run_date) * 100, 1) as pct_of_day
FROM url_cosharing_clusters
WHERE run_date >= today() - 7
GROUP BY run_date, evolution_type
ORDER BY run_date DESC, pct_of_day DESC;
```

**Stored-data caveat:** the cluster writer filters out `death` events before persisting (the sidecar computes them but never writes them), so `death` never appears in this table and **death rates cannot be measured from stored rows**. `pct_of_day` denominators cover only persisted categories (birth, continuation, merge, split). If a death count is operationally needed, derive it from a separate source (e.g., compare the day's cluster membership against the prior day's directly) rather than this table.

**Healthy ranges (provisional):**
- Continuation should dominate (60–80%) once clusters have stabilized (after day 2).
- With a 7-day rolling window advancing daily (6/7 data overlap), evolution is heavily skewed toward continuation. If continuation rate drops below 50%, investigate whether the Jaccard threshold needs retuning (see "Jaccard threshold guidance" below).
- Birth rate 10–20% (new clusters emerging daily).
- Merge/split rates low (5–10% combined). Death rate is not observable here.

#### Query 4: Run metadata health (dismantling execution)

```sql
SELECT
    run_date,
    knee_found,
    guardrail_triggered,
    accounts_raw,
    accounts_eligible,
    urls_eligible,
    graph_edges,
    edge_quantile,
    centrality_quantile,
    ROUND(min_component_density, 3) as min_density,
    flagged_accounts,
    ROUND(flagged_accounts / nullIf(accounts_eligible, 0) * 100, 2) as flagged_pct,
    cluster_count
FROM url_cosharing_runs
WHERE run_date >= today() - 14
ORDER BY run_date DESC;
```

**Healthy ranges (provisional):**
- **Denominator caveat:** `accounts_raw` is the pre-filter window population; `accounts_eligible` is what remains after the ≥10-unique-URLs eligibility filter (and SQL-layer exclusions, which surface as attrition between the two). The two ratios — `flagged_accounts / accounts_raw` and `flagged_pct` (`/ accounts_eligible`) — are therefore not comparable, and no repository source establishes an expected band for either. Track each ratio against your own deployment's history instead of a fixed target. The paper's coordinated-account share (0.4–1.5% of its full dataset populations, per Cinus et al. as cited in `url_cosharing/AGENTS.md`) is a dataset-specific observation, not an expectation for these stored ratios.
- Absolute `flagged_accounts` should sit in the low hundreds (paper observed 25–764). Investigate sustained values near the `MAX_FLAGGED_ACCOUNTS` ceiling (default 750).
- `knee_found = false` days are **correct behaviour**: they indicate no sharp phase transition in the density grid (no obvious knee = low confidence in a single optimal point). Alert only if paired with consecutive false runs and rising `accounts_eligible`.
- Frequent `guardrail_triggered = true` paired with rising `flagged_pct` signals the knee rule is being overridden: inspect the density surface (see "Density-Surface Calibration" below) before loosening `MAX_FLAGGED_FRACTION`.

### Density-Surface Calibration

The dismantling surface is a grid of (edge_quantile, centrality_quantile) pairs, each point yielding a component density and surviving node count. Operators inspect this surface offline to calibrate `DENSITY_FLOOR` and validate `MAX_FLAGGED_FRACTION`.

**How to read the surface:** Run `uv run python -m url_cosharing.calibrate` to dump the per-cell grid as TSV (columns: `edge_quantile`, `centrality_quantile`, `min_component_density`, `surviving_nodes`, `surviving_edges`, plus a summary footer). The calibrate module runs the similarity and dismantling stages **only** — it does not run Leiden CPM and does not evaluate cluster output, so it cannot be used to measure or sweep CPM resolution (see the re-tuning procedure below).

**Phase transitions:** A healthy surface shows a sharp density jump (phase transition) between two adjacent cells, indicating a transition from sparse to dense regions. The post-jump plateau is the natural equilibrium for the day's data. The jump cell is identified by inspecting the dumped surface; pick a candidate `DENSITY_FLOOR` just below the plateau, then re-run the sidecar over subsequent days and verify via Query 4.

**Tuning `DENSITY_FLOOR`:**
- Set it just below the post-jump plateau (e.g., if density jumps from 0.3 to 0.7, set `DENSITY_FLOOR` to 0.65).
- Too high: results in permanent `knee_found = false` (no cell survives the threshold), which is safe but provides no flagging.
- Too low: the knee rule flags weak phase transitions, producing noise and raising `flagged_pct`.
- Adjust incrementally (±0.05 steps) over 3–5 days and re-run Query 4 above to verify the effect.

**Validating the guardrail (`MAX_FLAGGED_FRACTION` + `MAX_FLAGGED_ACCOUNTS`):**
- The effective ceiling is `min(MAX_FLAGGED_FRACTION × accounts_eligible, MAX_FLAGGED_ACCOUNTS)`. The guardrail is an operational safety bound of this implementation — the paper prescribes no size cap; its threshold selection is the knee rule alone.
- If `flagged_accounts` regularly hugs the ceiling AND post-hoc triage shows false positives, the dismantling is over-flagging: raise `DENSITY_FLOOR` (quality lever) before touching the caps.
- If `guardrail_triggered = true` recurs on candidates with density ≥ 0.9 sitting just above the ceiling, the cap is clipping plausible cores: raise `MAX_FLAGGED_ACCOUNTS` in small steps and re-check precision.
- No source-verified sanity band exists for `flagged_accounts / accounts_raw`; record the ratio per run and investigate sustained shifts rather than gating on a fixed band (provisional).

### CPM Resolution Re-Tuning Procedure

Leiden CPM runs on the **dismantled core only** with cosine-similarity edge weights (not Newman weights; weights are ≤ 1 per edge). **The calibrate module does not participate in this procedure**: it stops at the dismantling surface and never runs Leiden CPM, so it cannot produce cluster metrics or sweep resolution values.

To re-tune `URL_COSHARING_RESOLUTION`:

**Step 1: Baseline.** Record Query 1 and Query 3 metrics (cluster counts, size distribution, evolution mix) from the current stored runs before changing anything.

**Step 2: Change resolution.** Set `URL_COSHARING_RESOLUTION` to the candidate value, then recompute the affected dates:

- **New dates:** the deployment's normal run cycle picks the new resolution up for dates it has not yet processed.
- **History:** use `uv run python -m url_cosharing.backfill START_DATE [END_DATE]`. `END_DATE` is inclusive and defaults to `START_DATE`.
- **Cover every day from the change point through the latest completed run date.** Days left on the old resolution keep evolution links (continuation/merge/split) pointing at clusters recomputed under the new one, corrupting the chain.
- **Backfill behaviour:** days are recomputed oldest→newest, and any error aborts the run rather than skipping a day (a gap would corrupt evolution tracking for later days). Re-running the full range is safe — existing rows for each run_date are overwritten.
- **Start-date bound:** a run_date's detection window is the `window_days` ending the day before it, so the earliest backfillable date is bounded by source-table retention. If retention no longer reaches the change point, a fully consistent chain cannot be reconstructed — prefer start dates within retention.
- **One lever at a time:** change only `URL_COSHARING_RESOLUTION` per pass; common starting candidates are 0.01–0.2 around the 0.05 default.

**Step 3: Compare.** Re-run Query 1 against the recomputed dates and compare cluster count and size distribution against the Step 1 baseline (e.g., ≤20% change in cluster count, provisional). Update `URL_COSHARING_RESOLUTION` to the chosen value.

**Step 4: Monitor.** After applying the change, re-run Query 1 for 3 days. Verify evolution-type mix remains continuation-dominant (subject to the death-exclusion caveat in Query 3).

### Tuning Levers

- **Density Floor (`URL_COSHARING_DENSITY_FLOOR`):** Default 0.5. Lower to flag more weak knees; raise to reduce noise. See "Density-Surface Calibration" above.
- **Max Flagged Fraction (`URL_COSHARING_MAX_FLAGGED_FRACTION`):** Default 0.05 (5% of eligible accounts; raised from 0.02 on 2026-07-07). One half of the guardrail ceiling `min(fraction × eligible, max_flagged_accounts)`; its remaining job is degenerate days when the eligible graph itself is tiny and flagging most of it would be implausible.
- **Max Flagged Accounts (`URL_COSHARING_MAX_FLAGGED_ACCOUNTS`):** Default 750. Absolute half of the guardrail ceiling, anchored to Cinus et al.'s observed core sizes (25–764 accounts across networks of 6k–178k). Observed coordinated cores are roughly constant in absolute size, so this bound — not the fraction — should govern normal days. Calibrate down only on precision evidence from post-hoc cluster triage (but fix false positives by raising `DENSITY_FLOOR` first); calibrate up only if runs repeatedly show `guardrail_triggered = true` on dense (≥0.9) candidates just above the cap.
- **Edge Epsilon (`URL_COSHARING_EDGE_EPSILON`):** Default 0.05. Similarity threshold for including edges; lower includes more weak ties.
- **Edge Quantile Grid (`URL_COSHARING_EDGE_QUANTILE_GRID`):** Default `0.50,0.60,0.70,0.80,0.90,0.95,0.99`. Coarser grid (fewer points) speeds computation; finer grid refines knee detection.
- **Centrality Quantile Grid (`URL_COSHARING_CENTRALITY_QUANTILE_GRID`):** Default `0.50,0.60,0.70,0.80,0.90,0.95,0.99`. Controls dismantling grid density; same semantics as edge quantile grid.
- **Min Unique URLs (`URL_COSHARING_MIN_UNIQUE_URLS`):** Default 10. Accounts sharing fewer URLs are excluded; raise to focus on heavy sharers.
- **Min URL Sharers (`URL_COSHARING_MIN_URL_SHARERS`):** Default 5. URLs shared by fewer accounts are excluded; raise to filter niche URLs.
- **Max URL DF Fraction (`URL_COSHARING_MAX_URL_DF_FRACTION`):** Default 0.90. Excludes URLs shared by more than this fraction of accounts (sklearn max_df semantics; a rarely-binding safety valve — viral downweighting is handled by TF-IDF). Lower to be more aggressive on viral filtering.
- **Window Days (`URL_COSHARING_WINDOW_DAYS`):** Default 7. Historical window for URL shares; raise to include older data (smoother, less volatile).
- **Resolution (`URL_COSHARING_RESOLUTION`):** Default 0.05. CPM parameter; see re-tuning procedure above.
- **Jaccard Threshold (`URL_COSHARING_JACCARD_THRESHOLD`):** Default 0.5 (strict). See "Jaccard threshold guidance" below.

### Jaccard Threshold Guidance

The Jaccard similarity threshold controls whether a cluster on day N and a cluster on day N+1 are considered the "same cluster" (continuation) or distinct (split/merge/birth/death). Both cluster detectors (URL and quote) match clusters the same way, each with its own threshold env var.

- **Default 0.5 (strict):** Clusters must share ≥50% of members to be linked. Best for detecting rapid composition changes.
- **~0.3 (loose):** Clusters must share ≥30% of members. Better for tracking long-lived communities with gradual member churn. Produces more continuations, fewer evolution events.

**Effect:** Lowering threshold increases continuation rate and decreases birth/death/merge/split rates. With the 7-day rolling window (6/7 daily overlap), evolution naturally skews toward continuation; adjust threshold if the observed balance seems off.

---

## Quote Post Co-Sharing Clusters

### Table: `quote_cosharing_clusters`

Validates cluster granularity and evolution for quote-post coordination.

Background: quote co-sharing builds a graph from co-quote pairs, filters pairs below `QUOTE_COSHARING_MIN_EDGE_WEIGHT` (raw pair counts), and runs Leiden CPM over **Newman-weighted** edges (Σ 1/(k_uri − 1) per shared URI per pair). This differs from URL co-sharing, which uses cosine-similarity weights and density dismantling — do not transfer URL dismantling thresholds or assumptions to this detector. Cluster `total_weight` remains the **raw co-quote pair-weight sum**, not the Newman weights used for community detection.

#### Query 1: Cluster count and size distribution

```sql
SELECT
    run_date,
    count() as cluster_count,
    countIf(member_count >= 2 AND member_count <= 5) as tiny_count,
    countIf(member_count >= 6 AND member_count <= 20) as small_count,
    countIf(member_count >= 21 AND member_count <= 100) as medium_count,
    countIf(member_count >= 101) as large_count,
    ROUND(countIf(member_count >= 2 AND member_count <= 5) / nullIf(count(), 0) * 100, 1) as tiny_pct,
    ROUND(countIf(member_count >= 101) / nullIf(count(), 0) * 100, 1) as large_pct,
    MIN(member_count) as min_size,
    MAX(member_count) as max_size,
    ROUND(AVG(member_count), 1) as avg_size
FROM quote_cosharing_clusters
WHERE run_date >= today() - 7
GROUP BY run_date
ORDER BY run_date DESC;
```

The `*_count` columns are raw counts; the `*_pct` columns are percentages of `cluster_count` (guarded with `nullIf`).

**Healthy ranges (provisional):**
- Start from the URL co-sharing bands as initial heuristics, then validate against your deployment — no quote-specific bands are established by code or tests. Cluster sizes smaller than URL clusters may indicate less coordination or more short-lived quote targets (both plausible); treat the direction as a signal to investigate, not a graded outcome.

#### Query 2: Total weight sanity

```sql
SELECT
    run_date,
    ROUND(AVG(total_weight), 1) as avg_total_weight,
    ROUND(quantile(0.5)(total_weight), 1) as p50_total_weight,
    ROUND(quantile(0.95)(total_weight), 1) as p95_total_weight,
    MAX(total_weight) as max_total_weight
FROM quote_cosharing_clusters
WHERE run_date >= today() - 7
GROUP BY run_date
ORDER BY run_date DESC;
```

**Healthy ranges (provisional):**
- Avg total_weight 1–5 (quoted URIs are more fragmented than URLs).
- P95 5–20 co-quotes; very high weights suggest coordinated quote-bombing campaigns.

#### Query 3: Evolution-type mix (birth/continuation/merge/split — no deaths stored)

```sql
SELECT
    run_date,
    evolution_type,
    count() as event_count,
    ROUND(count() / sum(count()) OVER (PARTITION BY run_date) * 100, 1) as pct_of_day
FROM quote_cosharing_clusters
WHERE run_date >= today() - 7
GROUP BY run_date, evolution_type
ORDER BY run_date DESC, pct_of_day DESC;
```

**Stored-data caveat:** as with URL clusters, the writer filters `death` events before persisting, so death rates cannot be measured from this table and `pct_of_day` covers only persisted categories.

**Healthy ranges (provisional):**
- Continuation dominance (50–70%, provisional) is the rough expectation given short-lived quote targets, but unlike URL clusters there is no 7-day rolling overlap guarantee; validate the mix against your deployment before treating any band as a gate.
- Birth rate 20–40% and moderate merge/split rates (10–20% combined) are unsourced starting points.

### CPM Resolution Re-Tuning Procedure

Same mechanism as URL co-sharing, adapted to this detector's weights and entry points:

1. **Baseline:** Record Query 1 and Query 3 metrics from current stored runs.
2. **Change resolution:** Set `QUOTE_COSHARING_RESOLUTION` to the candidate value and re-run the quote co-sharing sidecar over the affected dates using your deployment's normal run cycle (this detector has no documented backfill entry point; check its `AGENTS.md` before recomputing history).
3. **Compare:** Re-run Query 1 and compare against the baseline (e.g., ≤20% change in cluster count, provisional).
4. **Monitor:** Re-run Query 1 for several days; verify the evolution mix remains stable (subject to the death-exclusion caveat).

Remember this detector clusters on Newman weights with a raw-pair-count `min_edge_weight` filter — there is no density-dismantling stage and no `DENSITY_FLOOR` analogue here.

### Tuning Levers

- **Resolution (`QUOTE_COSHARING_RESOLUTION`):** Default 0.05.
- **Min edge weight (`QUOTE_COSHARING_MIN_EDGE_WEIGHT`):** Default 2. Applied to raw pair counts before graph construction; if too high, all pairs are filtered; if too low, noise pairs enter.
- **Jaccard threshold (`QUOTE_COSHARING_JACCARD_THRESHOLD`):** Default 0.5; see guidance under URL Co-Sharing.

---

## Escalation Procedures

Use this section as a router to the per-detector sections; per-detector guidance there takes precedence.

### Symptom: All flag rates are zero

**Possible cause:** Baseline queries failed or returned no data. Treat as a hypothesis to confirm, not a conclusion.

**Steps:**
1. Manually run the baseline generation queries (e.g., `signup_anomaly/src/signup_anomaly/queries.py`, `url_overdispersion/src/url_overdispersion/queries.py`) and confirm they return rows.
2. Check that `osprey_execution_results` table exists and is populated.
3. Inspect a baseline query's plan with ClickHouse `EXPLAIN SELECT ...` (or `EXPLAIN PIPELINE SELECT ...`) to confirm it is not doing an unexpected full scan or timing out.
4. Check ClickHouse logs for query errors or memory limits.

### Symptom: Flag rate is extremely high (>20%)

**Possible cause:** Threshold is too loose, or baseline computation is broken (returning all nulls → all fallback to population → very broad flag distribution).

**Steps:**
1. Check baseline_source split (Query 3 for each sidecar): if >50% of rows have `expected_lambda = 0` (typically under `baseline_source = 'population'`), the baseline is degenerate — for signup that means the population median itself is zero. There is no `zero_baseline` enum value; diagnose via `expected_lambda`.
2. Verify that rolling medians and variances are being computed: run a `rolling_volume_median IS NOT NULL` filter and count (URL/quote overdispersion).
3. Reduce FDR threshold by half (e.g., 0.05 → 0.025) and re-run next cycle.

### Symptom: q-value saturation (all q-values = 1.0)

**Possible cause (hypothesis, not deduction):** Often p-values near 1 — e.g., a zero or degenerate expected baseline, or entities not scored. Saturation can also follow from family size and BH behaviour on discrete p-values, so saturation alone does not prove p-values are all exactly 1.

**Steps:**
1. Check that expected_lambda (for counts) or expected_density_lambda (for density) are non-zero.
2. Verify rolling baseline queries return expected values (`rolling_median` and variance fields non-null and plausible).
3. Inspect family sizes (rows per granularity per signal per cycle) — very small families behave differently under BH.
4. Only after diagnosing baseline age/scope, consider increasing baseline_days (e.g., to 14–21); a longer window is a conditional remedy, not a first response.

### Symptom: Entropy signals are all 0.0 or all 1.0

**Possible cause:** Normalization is broken or all accounts have identical patterns.

**Steps:**
1. Verify Miller–Madow bias correction is applied: `hourly_entropy` should be raw bits (0–4.58 for the 24-bin hourly histogram), then normalized to [0, 1] by the achievable maximum. Interval entropy uses a different bin count, so its raw maximum differs — compare normalized columns.
2. Check that normalized entropies span [0, 1]; if all accounts cluster at one extreme, thresholds may be set incorrectly.
3. Run the joint distribution query (Query 2 for account_entropy) to inspect real distributions.

### Symptom: Clusters are all singletons or one giant component

**Possible cause:** CPM resolution is too high (singletons) or too low (giant component).

**Steps:**
1. Follow the detector's CPM resolution re-tuning procedure (URL or quote section above).
2. Check edge-weight semantics first: URL clusters use TF-IDF **cosine** similarity (weights ≤ 1 per edge); quote clusters use **Newman** pair weights over raw co-quote pairs (raw pair weight ≥ Newman weight by construction). Verify the right weight for the right detector.
3. Check min edge filters: `URL_COSHARING_EDGE_EPSILON` (cosine floor) and `QUOTE_COSHARING_MIN_EDGE_WEIGHT` (raw pair floor) — if too high, pairs are filtered; if too low, noise pairs enter.
4. Note the calibrate module only dumps the URL dismantling surface; it does not evaluate CPM clusters, so cluster metrics must come from the stored cluster tables (Queries 1–3).

---

## Summary Checklist

Interpret every numeric band below as provisional (see Purpose). When a diagnostic has too few rows or an immature history, record "insufficient evidence" and investigate — do not tune or fail the deployment on it.

- [ ] All tables (`pds_signup_anomalies`, `url_overdispersion_results`, `quote_overdispersion_results`, `account_entropy_results`, `url_cosharing_clusters`, `url_cosharing_membership`, `quote_cosharing_clusters`, `quote_cosharing_membership`) exist and have recent data.
- [ ] At least one complete cycle has been observed per sidecar; first-cycle rows are excluded from steady-state judgements.
- [ ] Signup: flag rate in low single digits (provisional); q-values spread across [0, 1]; baseline source mix consistent with baseline maturity (population dominance is normal in the first cycle).
- [ ] URL overdispersion: entity-dominant baseline after 3–5 days of mature history (provisional); volume and density q-values both show spread.
- [ ] Quote overdispersion: population-dominant baseline **is expected** (provisional 50–70%+) — do not apply the URL/signup entity-dominance gate here; check stability instead.
- [ ] Count-test sidecars: φ/dispersion diagnostics are not extreme (~0% or ~100% engagement). Note the URL/quote engagement share is a proxy (exact branch not reconstructible from stored rows); enforce no numeric band.
- [ ] Account entropy: bot-like rate 0.5–2% (provisional); Query 3 attribution partitions bot-like rows into the three secondary-signal categories and `hourly_only_invariant` is zero.
- [ ] Cluster sizes show neither an all-singleton dust nor one giant component; `*_pct` columns are true percentages (counts exist alongside).
- [ ] Evolution-type mix is continuation-dominant after stabilization, understanding that `death` rows are never persisted and death rates are not measurable from stored tables.
- [ ] If resolution tuning was performed, the change and before/after cluster metrics are documented (measured via stored cluster tables, not the calibrate module).

---

## References

All paths are relative to this repository (`osprey-sidecars`).

- Schema definitions: `clickhouse-init/02-signup-anomalies.sql`, `03-url-overdispersion.sql`, `04-account-entropy.sql`, `05-url-cosharing.sql`, `06-quote-cosharing.sql`, `07-quote-overdispersion.sql`
- Sidecar implementations: `signup_anomaly/src/signup_anomaly/`, `url_overdispersion/src/url_overdispersion/`, `quote_overdispersion/src/quote_overdispersion/`, `account_entropy/src/account_entropy/`, `url_cosharing/src/url_cosharing/`, `quote_cosharing/src/quote_cosharing/`
- Method notes per detector: `signup_anomaly/AGENTS.md`, `url_overdispersion/AGENTS.md`, `quote_overdispersion/AGENTS.md`, `url_cosharing/AGENTS.md`, `quote_cosharing/AGENTS.md`, `account_entropy/AGENTS.md`
- Calibration smoke-check script: `tools/sidecar_calibration_check.sh`
- Design documentation (`docs/statistical-sidecars.md`) lives in a separate repository and is not present in this checkout.
- Empirical anchor for the URL co-sharing dismantling method: Cinus, Minici, Luceri & Ferrara (WWW '25) — see `url_cosharing/AGENTS.md` for the reference used by this implementation. Numeric comparisons to that paper (population bands, core sizes) are quoted from it and remain subject to dataset differences.
