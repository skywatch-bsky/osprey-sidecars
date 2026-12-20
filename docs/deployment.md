# Deploying the sidecars into an Osprey deployment

The public [osprey-atproto](https://github.com/skywatch-bsky/osprey-atproto) deployment ships only its own ClickHouse init script (`clickhouse-init/01-init.sql`, which creates the three base columns of `osprey_execution_results`). The sidecars' output tables, and the two daily pair-generation materialized views used by `url_cosharing` and `quote_cosharing`, are owned by this repository (`clickhouse-init/02`–`07`). This page walks through wiring this repository into a running Osprey deployment as a git submodule, copying the SQL into the deployment's init directory, and verifying the result.

Before you start, make sure you have:

- A checkout of the public Osprey deployment repository with a working `docker-compose.yaml` (`clickhouse` and `clickhouse-init` services present) and `clickhouse-init/01-init.sql` in place.
- `git`, Docker with Docker Compose, and `CLICKHOUSE_PASSWORD` exported in your shell (the deployment's Compose file interpolates it).
- Network access to `https://github.com/skywatch-bsky/osprey-sidecars.git` (or a local mirror, via `--submodule-url`).

## Step 1: Run the setup script

From the Osprey deployment checkout:

```bash
/path/to/osprey-sidecars/tools/sidecar_deployment_setup.sh .
```

The script:

1. Validates that the target directory is an Osprey checkout (`docker-compose.yaml` and `clickhouse-init/01-init.sql` present) and aborts otherwise.
2. Registers this repository as a git submodule at `./sidecars` (mirroring how the SkyWatch deployment vendors the sidecars). If the submodule already exists, its checked-out commit is left exactly as you set it — the script never resets it to the recorded gitlink.
3. Copies the sidecar init scripts from `sidecars/clickhouse-init/` into the deployment's `clickhouse-init/` directory (today `02`–`07`; the submodule source directory defines the set, and the deployment's own `01-init.sql` is never touched). Identical files are skipped; changed files are overwritten after a printed diff summary (the submodule is the source of truth); files that no longer exist in the submodule produce a loud warning.
4. Prints the remaining manual steps.

Options: `--submodule-url URL` (default: the public GitHub repository) and `--sidecars-path PATH` (default: `sidecars`). Run the script from anywhere; the first argument is the deployment checkout path (default: the current directory).

## Step 2: Add the sidecar service blocks

Add the `x-` blocks and the six sidecar service entries to your deployment's `docker-compose.yaml`, following the [Configuration and Docker Compose](https://github.com/skywatch-bsky/osprey-sidecars#configuration-and-docker-compose) example in the sidecars README. The example assumes the sidecars submodule lives at `./sidecars/`, which is what Step 1 sets up.

`exact_dup_classifier` has extra requirements (`TYPESAFE_API_KEY`, `OZONE_*` credentials); see [its README](https://github.com/skywatch-bsky/osprey-sidecars/tree/main/exact_dup_classifier) before adding it.

## Step 3: Make the init loop fail fast

The deployment's `clickhouse-init` service loops over `/docker-entrypoint-initdb.d/*.sql` and the loop's exit status is the **last** file's: if a middle script fails, the service still exits 0 and the stack boots half-initialized — sidecar tables missing, and the sidecars crash-looping or silently producing nothing. Add a Compose override that makes the loop stop at the first failure. Create `docker-compose.override.yaml` in the deployment checkout:

```yaml
services:
  clickhouse-init:
    command:
      - |
        set -e
        for f in /docker-entrypoint-initdb.d/*.sql; do
          echo "Running $$f..."
          clickhouse-client --host clickhouse --password ${CLICKHOUSE_PASSWORD} --queries-file "$$f" || exit 1
        done
```

This replaces only the init service's `command`; everything else (`depends_on`, volume mount, entrypoint) is inherited from the deployment's `docker-compose.yaml`. The `$$f` escaping is Compose's: `$$` reaches the container's shell as a literal `$`, while `${CLICKHOUSE_PASSWORD}` is interpolated by Compose itself at parse time, exactly as the deployment's own compose file does.

## Step 4: Bring up and verify

From the deployment checkout, with `CLICKHOUSE_PASSWORD` exported:

```bash
docker compose up -d
docker compose ps
```

`clickhouse-init` should show `Exit 0`. If it shows any other exit code, see [Troubleshooting](#troubleshooting) — do not ignore it.

Check that all sidecar tables and both pair-generation views exist:

```bash
docker compose exec clickhouse clickhouse-client --password "$CLICKHOUSE_PASSWORD" \
  --query "SELECT name, engine FROM system.tables WHERE database = 'default' AND (engine = 'MaterializedView' OR name LIKE '%cosharing%')"
```

Expect `url_cosharing_pairs_mv` and `quote_cosharing_pairs_mv` with engine `MaterializedView`, plus the sidecar tables (`pds_signup_anomalies`, `*_overdispersion_results`, `account_entropy_results`, and the `*_cosharing_*` tables).

Check the views' refresh status:

```bash
docker compose exec clickhouse clickhouse-client --password "$CLICKHOUSE_PASSWORD" \
  --query "SELECT view, status, last_success_time FROM system.view_refreshes WHERE database = 'default'"
```

Both views should show a recent `last_success_time` (the first refresh runs immediately at view creation).

Start the sidecars and check their startup logs — each prints a line like:

```text
starting url-cosharing detector (interval=3600s)
```

On a fresh volume the pairs tables stay empty until the worker has ingested a full day: the views compute `yesterday()`'s pairs, so rows appear after the first daily refresh once the worker has written yesterday's events to `osprey_execution_results`. The sidecars themselves poll on their own intervals and tolerate empty source tables.

## Updating the sidecars

The sidecar code and its SQL schema live in the submodule; the deployment records the submodule commit you pin.

1. Update the submodule checkout to the release you want:

   ```bash
   git submodule update --remote sidecars
   ```

2. **Stage and commit the updated gitlink before re-running the setup script** — the commit records which sidecar version your deployment runs:

   ```bash
   git add sidecars
   git commit -m "Bump sidecars submodule"
   ```

3. Re-run the setup script. It leaves the checked-out submodule commit untouched and re-copies only the changed SQL files. All statements in `02`–`07` are idempotent (`CREATE ... IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`), so re-running them on an initialized database is safe.

Two migrations are documented for deployments that applied older revisions of the sidecar SQL, in the comment blocks of [clickhouse-init/05-url-cosharing.sql](https://github.com/skywatch-bsky/osprey-sidecars/blob/main/clickhouse-init/05-url-cosharing.sql): recreating the pairs view/table to pick up APPEND semantics, and `ALTER TABLE default.url_cosharing_membership REMOVE TTL` to align membership retention with the current schema.

## Troubleshooting

**`clickhouse-init` exited nonzero.** The fail-fast override stopped the loop at the first broken script. Apply the files manually one at a time to see the error:

```bash
docker compose cp clickhouse-init/05-url-cosharing.sql clickhouse:/tmp/
docker compose exec clickhouse clickhouse-client --password "$CLICKHOUSE_PASSWORD" --queries-file /tmp/05-url-cosharing.sql
```

Fix the underlying cause (or pin the submodule to a revision whose SQL matches your server) and re-run `docker compose up -d clickhouse-init`.

**Pairs tables stay empty on a fresh install.** The views read rule columns (`FacetLinkList`, `PostEmbedRecordUri`, ...) of `osprey_execution_results`; the columns are pre-created by `05`/`06`, but a ruleset that never emits those fields produces no rows. Verify the worker is ingesting and that your ruleset computes the fields the views reference (`docs/calibration.md` lists the expected fields). Note the views only compute `yesterday()`'s pairs, and only for URLs/quoted URIs shared by at least three accounts on that day — quiet days legitimately produce zero rows.

**A day is partially populated after a failed refresh.** APPEND refreshes are non-atomic: a refresh that commits a prefix and then fails leaves that day incomplete, and the per-date guard then skips it on retry. Recover by deleting the partial day and refreshing (rebuilds only `yesterday()`, which is the only day the views compute):

```bash
docker compose exec clickhouse clickhouse-client --password "$CLICKHOUSE_PASSWORD" \
  --multiquery --query "
  ALTER TABLE default.url_cosharing_pairs DELETE WHERE date = yesterday() SETTINGS mutations_sync = 1;
  SYSTEM REFRESH VIEW default.url_cosharing_pairs_mv;
  SYSTEM WAIT VIEW default.url_cosharing_pairs_mv;"
```

`ALTER TABLE ... DELETE` is asynchronous by default; `SETTINGS mutations_sync = 1` blocks until the mutation finishes, so the refresh cannot re-read the stale partial day (alternatively poll `system.mutations` until the mutation is done). Run the same three statements for `quote_cosharing_pairs` / `quote_cosharing_pairs_mv`. A day **older** than yesterday cannot be rebuilt this way — the views pin `yesterday()` in their SELECT, so replaying older failed dates has no supported procedure.
