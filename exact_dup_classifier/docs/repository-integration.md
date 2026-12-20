# Repository documentation integration

Last reviewed 2026-12-20. This note records documentation corrections for
`exact_dup_classifier` that reach beyond its directory, with their current
status. Treat it as a change-request record, not current documentation, and
delete it once every item below is applied or rejected. The build-time edit
restriction that originally scoped edits to `exact_dup_classifier/` no longer
bounds the repository README, which received corrections on 2026-12-20
(compose environment names, FDR scoping, a classifier deployment note); the
table entry below remains a separate, still-pending proposal.

## Repository README — classifier table entry (not applied)

Proposed replacement for the classifier row, adding an "Action" column. The
current row ("Exact duplicate flood spam"; "TypeSafe Jev classification of
`ExactDuplicateFloodRule` episodes") is also defensible, so apply or reject
this wording as a whole.

| Sidecar | Detects | Method | Output Table | Action |
|---|---|---|---|---|
| [exact_dup_classifier](exact_dup_classifier/) | ExactDuplicateFloodRule episode triage | TypeSafe Jev episode classification | `exact_dup_flood_jev_results` | Auto-labels account `spam` above P>0.75; dry-run by default |

The other sidecars can leave the new Action column blank.

The classifier requires `TYPESAFE_API_KEY`, the `OSPREY_CLICKHOUSE_*` settings,
and `OZONE_HANDLE`, `OZONE_ADMIN_PASSWORD`, `OZONE_DID`, `OZONE_PDS` for live
writes. `DRY_RUN` defaults to true. The pipeline is text-only by construction:
it never fetches images or blobs, per the media-retrieval policy. Sexual
self-labels do not gate labeling under the 2026-11-20 operator amendment;
the sidecar README states the same amendment more broadly as covering gating,
deferral, and suppression, while this note's earlier draft called it
"restricts media retrieval only".

## Calibration guide — stale premise, nothing to edit

`docs/calibration.md` currently has no classifier section and contains no
self-label probability column or deferral wording, so the original
instruction has no target. The instruction said: in the classifier section,
recommend reviewing `classification`, `p_true_positive`, `label_error`, and
evidence in `decision_json`; keep all valid judgments (including
below-threshold and dry-run decisions) recorded and not replayed
automatically; reconcile partial Ozone failures manually; run one instance;
treat the 0.75 probability gate as strictly greater-than, not an FDR target;
and remove the old self-label probability column and deferral wording. Those
review points remain valid if a classifier section is added later.

## Result table

The sidecar creates `exact_dup_flood_jev_results` with no self-label
probability column. No live database migration was run. If the cancelled
draft was deployed, reconcile its existing schema and stored decisions before
starting this version; `CREATE TABLE IF NOT EXISTS` does not migrate an
existing table.
