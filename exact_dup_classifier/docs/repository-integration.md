# Repository documentation integration

Edits in this build are restricted to `exact_dup_classifier/`. The repository
README and calibration guide already contained edits from the earlier draft;
they still need these corrections when changes outside this directory are allowed.

## Repository README

Replace the classifier table entry with:

| Sidecar | Detects | Method | Output Table | Action |
|---|---|---|---|---|
| [exact_dup_classifier](exact_dup_classifier/) | ExactDuplicateFloodRule episode triage | TypeSafe Jev episode classification | `exact_dup_flood_jev_results` | Auto-labels account `spam` above P>0.75; dry-run by default |

The other sidecars can leave the new Action column blank.

The classifier requires `TYPESAFE_API_KEY`, the `OSPREY_CLICKHOUSE_*` settings,
and `OZONE_HANDLE`, `OZONE_ADMIN_PASSWORD`, `OZONE_DID`, `OZONE_PDS` for live writes.
`DRY_RUN` defaults to true. The pipeline is text-only by construction: it never
fetches images or blobs. Sexual self-labels do not gate labeling under the
2026-11-20 operator amendment, which restricts media retrieval only.

## Calibration guide

In the classifier section, recommend reviewing `classification`,
`p_true_positive`, `label_error`, and evidence in `decision_json`. All valid
judgments, including below-threshold and dry-run decisions, remain recorded and
are not replayed automatically. Reconcile partial Ozone failures manually and
run one instance. The 0.75 probability gate is strictly greater-than, not an FDR
target. Remove the old self-label probability column and deferral wording.

## Result table

The sidecar creates `exact_dup_flood_jev_results` with no self-label probability
column. No live database migration was run. If the cancelled draft was deployed,
reconcile its existing schema and stored decisions before starting this version;
`CREATE TABLE IF NOT EXISTS` does not migrate an existing table.
