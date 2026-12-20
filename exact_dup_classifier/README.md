# Exact duplicate flood classifier

Classifies `ExactDuplicateFloodRule` episodes with TypeSafe Jev (`jev-1.14.0`).
The pipeline is text-only by construction: it never fetches images or blobs.
This complies with the media-retrieval policy. Sexual self-labels do not gate,
defer, or suppress labeling, per the 2026-11-20 operator amendment.

## Run

```bash
cd exact_dup_classifier
uv sync
uv run python -m exact_dup_classifier.main
```

Set secrets through your deployment secret store, not command-line arguments.
`DRY_RUN=true` by default: TypeSafe is called and decisions are persisted, but no
Ozone client is created. Set `DRY_RUN=false` explicitly to enable account labels.

## Environment

| Variable | Default | Purpose |
|---|---|---|
| `TYPESAFE_API_KEY` | required | TypeSafe API credential, including in dry-run |
| `OZONE_HANDLE` | required for live writes | Moderator handle |
| `OZONE_ADMIN_PASSWORD` | required for live writes | Moderator password |
| `OZONE_DID` | required for live writes | Moderator DID (`createdBy`) |
| `OZONE_PDS` | required for live writes | Bare hostname, without scheme or path |
| `OSPREY_CLICKHOUSE_HOST` | `localhost` | ClickHouse HTTP host |
| `OSPREY_CLICKHOUSE_PORT` | `8123` | ClickHouse HTTP port |
| `OSPREY_CLICKHOUSE_USER` | `default` | ClickHouse user |
| `OSPREY_CLICKHOUSE_PASSWORD` | `clickhouse` | ClickHouse password |
| `OSPREY_CLICKHOUSE_DB` | `default` | Database containing source and results tables |
| `POLL_INTERVAL_SECONDS` | `300` | Delay between cycles |
| `LOOKBACK_HOURS` | `24` | Initial discovery window and watermark overlap |
| `MAX_EPISODES_PER_CYCLE` | `100` | Maximum episodes processed per cycle |
| `P_TP_THRESHOLD` | `0.75` | Strict probability gate, not an FDR target |
| `DRY_RUN` | `true` | Record decisions without Ozone writes |
| `ACKNOWLEDGE` | `true` | Acknowledge after label and evidence comment |
| `MAX_CITATIONS` | `3` | Two or three distinct, spread post citations |

Optional telemetry follows the other sidecars:
`EXACT_DUP_CLASSIFIER_OTEL_ENABLED` (false),
`EXACT_DUP_CLASSIFIER_OTEL_TRACES_ENABLED` and
`EXACT_DUP_CLASSIFIER_OTEL_METRICS_ENABLED` (follow enabled),
`EXACT_DUP_CLASSIFIER_OTEL_SERVICE_NAME` (`exact-dup-classifier`),
`EXACT_DUP_CLASSIFIER_OTEL_SERVICE_VERSION` (`0.1.0`),
`EXACT_DUP_CLASSIFIER_OTEL_ENVIRONMENT` (`local`), and
`OTEL_EXPORTER_OTLP_ENDPOINT` (exporter default).
No account identifiers or post text are emitted as telemetry attributes.

## Decisions and evidence

One `system_one` request contains a single four-option `classification` Choice:
`true_positive`, `false_positive`, `novel`, or `uncertain`. Automatic labeling
requires `true_positive`, `P(true_positive) > P_TP_THRESHOLD`, and dry-run
disabled. The default threshold is 0.75: exactly 0.7500 does not label, while
0.7501 does. All valid decisions are stored, including below-threshold results.
Classification uses text and account statistics only, with no media retrieval.

At least two distinct single-line verbatim citations are required for a label.
Multiline or missing excerpts fail closed rather than modifying quoted text.
Comments distinguish rule-hit row count from distinct post count.
The prompt text is defined entirely in `classifier.py`:
`CLASSIFICATION_INSTRUCTIONS` carries the rule semantics, generic spam
criteria, and the three precedent gists, and `CRITERIA` defines the four
options. The repository contains no historical audit prompt; this wording
makes no claim of byte-for-byte reproduction of one, and no new precision
validation has been performed.

## Persistence and operational limits

`exact_dup_flood_jev_results` is created automatically. Every valid judgment
is persisted — below-threshold results, dry-run decisions, and write failures
included — with model output, policy settings, evidence and episode state in
`decision_json`. The stored display sample is truncated, but the hash and the
model input are not. Dry-run decisions are stored under the same dedup key as
live decisions, so they are **not** automatically replayed when live mode is
enabled; review them separately before enabling live writes.

Deduplication and discovery share one key: a DID plus the SHA-256 of the
**full** cleaned text. Discovery counts rule-hit rows, not every post made
before the rule fired, and applies an uncorrelated DID/text-hash exclusion
against the results table: a later episode with exactly the same DID and
cleaned text is suppressed for the lifetime of that table. The watermark is
`max(first_seen)`, with a lookback overlap for retrying earlier unrecorded
episodes; discovery uses inclusive boundaries and oldest-first order.
Failures before a valid judgment are logged and remain eligible within that
window.

Ozone uses synchronous HTTPS with a 30-second timeout and no retries. The client
caches its session and clears it on failure without retrying the write. Each
label attempt emits the label (including evidence),
emits the non-sticky evidence comment, then optionally acknowledges. These are
separate, non-transactional calls. Partial success is recorded in
`auto_labeled` and `label_error`; failures are not automatically retried.
A label-request timeout can leave the remote result unknown: operators must
reconcile these errors in Ozone rather than assume no label was applied.

Run **one instance only**: the MergeTree table has no unique constraint or
atomic claim. An insert failure after a successful label, a crash in that gap,
or multiple concurrent instances can produce duplicate moderation events.

The source table must expose `ExactDuplicateFloodRule`, `UserId`, `Handle`,
`AccountCreatedAt`, `AccountAgeSeconds`, `PostsCount`, `FollowersCount`,
`PostText`, `PostTextCleaned`, `AtUri`, and `__timestamp`.

## Tests

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run ty check
```

Tests use fabricated data, fake clients and HTTP mock transports. They do not
contact ClickHouse, Ozone, TypeSafe, or an OTLP collector.
