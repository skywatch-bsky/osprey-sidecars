# Exact Dup Classifier Sidecar

Last verified: 2026-11-29

## Purpose

Classifies `ExactDuplicateFloodRule` episodes from `osprey_execution_results` with TypeSafe Jev and writes decisions to `exact_dup_flood_jev_results`. Automatic labeling additionally requires a `true_positive` decision with `P(true_positive) > P_TP_THRESHOLD` (default 0.75) and dry-run disabled; `DRY_RUN=true` is the default, so TypeSafe is called and decisions are persisted but no Ozone client is created.

## Architecture

Functional Core / Imperative Shell:
- `config.py` — env var parsing into frozen dataclasses (Core)
- `queries.py` — SQL query generation for episode discovery and persistence (Core)
- `classifier.py` — TypeSafe Jev classification logic and threshold decisions (Core)
- `db.py` — ClickHouse client wrapper for episode fetch and decision insert (Shell)
  - Creates the ClickHouse client with `compress=False` to avoid response-decompression corruption with clickhouse-connect 1.13 / ClickHouse server 24.1.
- `ozone.py` — Ozone HTTPS client for labels, evidence comments, acknowledge (Shell)
- `telemetry.py` — OpenTelemetry setup and low-cardinality helpers (Shell)
- `main.py` — polling loop, watermarking, signal handling (Shell)

## Contract

- **Input:** `osprey_execution_results` rows tagged `ExactDuplicateFloodRule` (episode posts with text and account statistics; text-only by construction — images and blobs are never fetched)
- **Output:** `exact_dup_flood_jev_results` (one decision per episode: model output, policy settings, evidence and episode state in `decision_json`), plus optional Ozone label / evidence comment / acknowledge writes
- **Dependencies:** ClickHouse, TypeSafe (`typesafe-sdk`), httpx (Ozone), OpenTelemetry. No imports from osprey_worker or other sidecars.

## Policy guardrails

- A label requires at least two distinct, verbatim single-line citations; multiline or missing excerpts fail closed rather than modifying quoted text.
- Deduplication key is DID + SHA-256 of the full cleaned text; later episodes with the same key are suppressed (lifetime dedup).
- The watermark is `max(first_seen)` with a lookback overlap; discovery counts rule-hit rows, not every post made before the rule fired.
- Run **one instance only**: the MergeTree results table has no unique constraint or atomic claim, so concurrent instances can produce duplicate moderation events.
- Ozone writes are separate, non-transactional calls with no retries; a label-request timeout can leave the remote result unknown and must be reconciled in Ozone.

## Commands

- `cd exact_dup_classifier && uv run pytest` — Run tests
- `cd exact_dup_classifier && uv run ruff check` — Lint
- `cd exact_dup_classifier && uv run ty check` — Type check
- `docker build -t exact-dup-classifier exact_dup_classifier/` — Build image (compose service lives in the main Osprey repo)


## OpenTelemetry

`telemetry.py` is imperative shell. Functional core modules must not import OpenTelemetry; keep OTel setup and span/metric helpers in `telemetry.py` and orchestration calls in `main.py`.

Allowed dimensions are fixed stage names, coarse counts, booleans, granularity where applicable, `window_days` where applicable, and `error.type`. Do not emit high-cardinality or sensitive values, including user_id, sample_rkeys, rkey, DIDs, URLs/domains, quoted URIs, PDS hosts, rkeys, sample arrays, table names, SQL/query text, credentials, or exception messages. In particular no account identifiers or post text are emitted as telemetry attributes.

Run tests with `cd exact_dup_classifier && uv run pytest`.
