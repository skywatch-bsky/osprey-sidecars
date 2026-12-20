# Osprey Sidecars

Last verified: 2026-12-20

Agent-facing repo map. Operator-facing install, configuration, and deployment
instructions live in `README.md` and `docs/`; link to them rather than copying them.

## Structure

- Seven sidecar packages, each a standalone `uv` project (Python 3.14, `uv_build`,
  own `pyproject.toml` / `uv.lock` / `Dockerfile`): `account_entropy`,
  `signup_anomaly`, `url_overdispersion`, `quote_overdispersion`, `url_cosharing`,
  `quote_cosharing`, `exact_dup_classifier`. The repo is intentionally not a uv
  workspace — there is no root `pyproject.toml`.
- Every sidecar directory has its own `AGENTS.md` holding its domain contracts.
  Read it before working in that sidecar; keep domain knowledge there, not here.
- `clickhouse-init/` — sidecar-owned SQL (`02`–`07`) that deployments apply to
  ClickHouse (contracts below).
- `tests/` — repo-level contract tests, run from the repo root (see Commands).
- `tools/` — `sidecar_deployment_setup.sh` (deployment wiring), `ft_guard.py`
  (pytest plugin enforcing a free-threaded PEP 703 session via
  `uv run --python 3.14t pytest -p ft_guard`), `sidecar_calibration_check.sh`
  (daily operational calibration report).
- `docs/` — `deployment.md` (operator deployment walkthrough) and
  `calibration.md` (calibration methodology the sidecars reference).

## Deployment wiring

Deployments consume this repository as the `sidecars` git submodule.
`tools/sidecar_deployment_setup.sh` registers the submodule and copies
`clickhouse-init/*.sql` into the deployment's `clickhouse-init/` directory, where
the submodule copy is the source of truth for `02`–`07`. The engine's
`01-init.sql` lives only in the deployment checkout and is never copied or
overwritten.

## clickhouse-init contracts

- Keep every statement idempotent (`CREATE ... IF NOT EXISTS`,
  `ADD COLUMN IF NOT EXISTS`) and preserve the migration note blocks: the setup
  script re-applies all files to existing databases on every run.
- `05-url-cosharing.sql` and `06-quote-cosharing.sql` pre-create the worker rule
  columns their views read, and define `REFRESH EVERY 1 DAY APPEND` views with a
  per-date guard that makes a same-day re-refresh a no-op. Fresh installs get
  `url_cosharing_membership` without a TTL; `05` documents the `REMOVE TTL`
  migration that aligns older deployments.
- Pair script changes with `tests/test_clickhouse_init.py` (structural contracts).
  Live verification is `tests/test_init_scripts_integration.py`, gated by
  `SIDECAR_INIT_INTEGRATION_CH_HOST`: point it only at a fresh disposable server,
  since the fixture applies `02`–`07` in order against fixed table names.

## Commands

- `uv run --with pytest pytest tests/test_repo_contracts.py` — repo-wide toolchain
  contracts (uv_build, Python 3.14, ruff/ty config, clickhouse-connect pin,
  Dockerfile shape) plus the free-threading results schema in
  `tests/ft_results.json`. Run the other `tests/test_*.py` the same way;
  `tests/init_scripts.py` holds their shared comment-aware SQL splitter.
- Per sidecar: `cd <sidecar> && uv run pytest`, `uv run ruff check`,
  `uv run ty check`. The per-sidecar `uv.lock` files are committed and pinned by
  the repo contracts; regenerate them in the sidecar when changing dependencies.

## Documentation boundaries

Documentation content is not under test, with one exception that is effectively
code: `tests/test_sidecar_deployment_setup.py` extracts the fail-fast compose
override from `docs/deployment.md` verbatim and executes it against a disposable
ClickHouse container, so that YAML block and the test change together. Update
`Last verified:` dates (ISO format) whenever you confirm a file still matches the
code.
