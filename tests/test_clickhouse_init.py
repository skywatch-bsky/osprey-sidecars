"""Structural contracts for the clickhouse-init sidecar scripts (gh #17).

Run from the repo root (stdlib + pytest only):

    uv run --with pytest pytest tests/test_clickhouse_init.py

These tests pin the fresh-install fixes for the two cosharing refreshable
materialized views: APPEND semantics, the per-date re-refresh guard,
pre-created rule columns with sink-matching types, the
url_cosharing_membership TTL removal, and the idempotency markers that keep
the scripts safe to re-apply on existing deployments.
"""

import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from init_scripts import INIT_DIR, init_script_paths, split_sql_statements  # noqa: E402

URL_SCRIPT = '05-url-cosharing.sql'
QUOTE_SCRIPT = '06-quote-cosharing.sql'

COSHARING_SCRIPTS = [URL_SCRIPT, QUOTE_SCRIPT]

# Types must match the worker sink's inference exactly (strings ->
# Nullable(String), lists -> Array(String)); the sink DESCRIBEs the table and
# treats pre-existing columns as known, so it never re-types them.
EXPECTED_PRECREATED_COLUMNS = {
    URL_SCRIPT: {
        'FacetLinkList': 'Array(String)',
        'Collection': 'Nullable(String)',
        'OperationKind': 'Nullable(String)',
        'UserId': 'Nullable(String)',
    },
    QUOTE_SCRIPT: {
        'PostEmbedRecordUri': 'Nullable(String)',
        'PostEmbedRecordWithMediaUri': 'Nullable(String)',
        'Collection': 'Nullable(String)',
        'OperationKind': 'Nullable(String)',
        'UserId': 'Nullable(String)',
    },
}

MV_TARGETS = {
    URL_SCRIPT: ('default.url_cosharing_pairs_mv', 'default.url_cosharing_pairs'),
    QUOTE_SCRIPT: ('default.quote_cosharing_pairs_mv', 'default.quote_cosharing_pairs'),
}

INIT_SCRIPTS = init_script_paths()

# Uppercase tokens of the MV SELECT that are SQL keywords, not rule columns.
# Rule columns are CamelCase by convention; anything capitalized that is not
# in this set must be pre-created on osprey_execution_results.
MV_SELECT_KEYWORDS = {
    'SELECT',
    'AS',
    'FROM',
    'WHERE',
    'AND',
    'OR',
    'NOT',
    'IN',
    'GROUP',
    'BY',
    'HAVING',
    'INNER',
    'JOIN',
    'ON',
    'WITH',
    'DISTINCT',
}


def _read(script: str) -> str:
    return (INIT_DIR / script).read_text(encoding='utf-8')


def _statements(script: str) -> list[str]:
    return split_sql_statements(_read(script))


def _mv_statement(script: str) -> str:
    statements = _statements(script)
    mv = [stmt for stmt in statements if stmt.startswith('CREATE MATERIALIZED VIEW')]
    assert len(mv) == 1, f'{script} must define exactly one materialized view'
    return mv[0]


def test_mv_uses_append() -> None:
    """APPEND must sit between the REFRESH clause and the TO target, so each
    daily refresh appends instead of replacing the pairs table."""
    for script in COSHARING_SCRIPTS:
        mv_name, target = MV_TARGETS[script]
        ddl = re.compile(
            r'CREATE MATERIALIZED VIEW IF NOT EXISTS '
            + re.escape(mv_name)
            + r'\s+REFRESH EVERY 1 DAY\s+APPEND\s+TO '
            + re.escape(target)
            + r'\b'
        )
        assert ddl.search(_read(script)), f'{script}: APPEND is missing or misplaced in the MV DDL'


def test_per_date_guard_present() -> None:
    """Each MV SELECT must skip days already in its own pairs table, so a
    same-day re-refresh does not double the appended rows."""
    for script in COSHARING_SCRIPTS:
        mv_name, target = MV_TARGETS[script]
        guard = re.compile(
            r'yesterday\(\)\s*NOT\s+IN\s*\(\s*SELECT\s+DISTINCT\s+date\s+FROM\s+'
            + re.escape(target)
            + r'\s*\)'
        )
        match = guard.search(_read(script))
        assert match, f'{script}: per-date guard against {target} is missing'
        assert match.start() > _read(script).index(mv_name), f'{script}: guard must live inside the MV SELECT'


def test_precreates_rule_columns() -> None:
    """Each file pre-creates exactly the rule columns its MV references, with
    sink-inferred types, before the MV DDL."""
    alter_re = re.compile(
        r'ALTER TABLE default\.osprey_execution_results\s+'
        r'ADD COLUMN IF NOT EXISTS\s+`?(\w+)`?\s+([A-Za-z0-9]+(?:\([^)]*\))?)\s*;'
    )
    for script in COSHARING_SCRIPTS:
        text = _read(script)
        precreated = dict(alter_re.findall(text))
        assert precreated == EXPECTED_PRECREATED_COLUMNS[script], (
            f'{script}: pre-created columns/types drift from the sink inference'
        )
        mv_index = text.index('CREATE MATERIALIZED VIEW')
        last_alter_end = max(match.end() for match in alter_re.finditer(text))
        assert last_alter_end < mv_index, f'{script}: pre-create ALTERs must run before the MV DDL'


def test_mv_select_references_only_precrcolumns() -> None:
    """Fail when the MV SELECT starts referencing a rule column that is not
    pre-created (neither a base ``__``-prefixed column nor in the expected
    set) — the fresh-install failure this fix closes."""
    for script in COSHARING_SCRIPTS:
        mv_stmt = _mv_statement(script)
        select_body = mv_stmt.split('AS', 1)[1]
        identifiers = set(re.findall(r'\b[A-Z][A-Za-z0-9_]*\b', select_body))
        unknown = identifiers - MV_SELECT_KEYWORDS - set(EXPECTED_PRECREATED_COLUMNS[script])
        assert not unknown, (
            f'{script}: MV SELECT references columns that are not pre-created: {sorted(unknown)}'
        )


def test_membership_no_ttl() -> None:
    """Fresh installs no longer declare the 7-day TTL on
    url_cosharing_membership, and 05 documents the REMOVE TTL migration for
    deployments that applied the old script."""
    membership = next(
        stmt
        for stmt in _statements(URL_SCRIPT)
        if stmt.startswith('CREATE TABLE IF NOT EXISTS default.url_cosharing_membership')
    )
    assert 'TTL' not in membership
    migration = re.compile(r'^--\s*ALTER TABLE default\.url_cosharing_membership REMOVE TTL;', re.MULTILINE)
    assert migration.search(_read(URL_SCRIPT)), '05 must document the REMOVE TTL migration'


def test_pairs_keep_rolling_ttl() -> None:
    """The pairs tables keep their intended 7-day TTL — that rolling window
    is the retention design, not a bug."""
    for script in COSHARING_SCRIPTS:
        _, target = MV_TARGETS[script]
        pairs = next(
            stmt for stmt in _statements(script) if stmt.startswith(f'CREATE TABLE IF NOT EXISTS {target}')
        )
        assert 'TTL date + INTERVAL 7 DAY DELETE' in pairs, f'{script}: pairs table lost its rolling TTL'


def test_statements_are_rerunnable() -> None:
    """Every CREATE keeps IF NOT EXISTS and every ADD COLUMN ALTER keeps
    IF NOT EXISTS, so re-applying the scripts on existing deployments is a
    no-op instead of an error."""
    for path in INIT_SCRIPTS:
        for stmt in split_sql_statements(path.read_text(encoding='utf-8')):
            if re.match(r'CREATE (TABLE|MATERIALIZED VIEW)', stmt):
                assert 'IF NOT EXISTS' in stmt, f'{path.name}: {stmt.splitlines()[0]!r} lost IF NOT EXISTS'
            if re.match(r'ALTER TABLE .* ADD COLUMN', stmt):
                assert 'IF NOT EXISTS' in stmt, f'{path.name}: {stmt.splitlines()[0]!r} lost IF NOT EXISTS'


def test_experimental_refreshable_set_present() -> None:
    """The refreshable-MV feature flag must stay set ahead of the MV DDL in
    both cosharing scripts."""
    for script in COSHARING_SCRIPTS:
        text = _read(script)
        set_stmt = 'SET allow_experimental_refreshable_materialized_view = 1;'
        assert set_stmt in text, f'{script}: refreshable-MV SET is missing'
        assert text.index(set_stmt) < text.index('CREATE MATERIALIZED VIEW'), (
            f'{script}: SET must run before the MV DDL'
        )


def test_statement_splitter_strips_comments_before_semicolons() -> None:
    """Regression test for the splitter the integration fixture relies on:
    semicolons inside ``--`` comments (migration notes, prose like
    ``idempotent; fresh installs ...``) must not split statements."""
    synthetic = '-- migration: drop view; not a real statement\nSELECT 1;\n'
    assert split_sql_statements(synthetic) == ['SELECT 1']
    naive = [part.strip() for part in synthetic.split(';') if part.strip()]
    assert naive != ['SELECT 1'], 'synthetic case must actually differ from a naive split'

    for path in INIT_SCRIPTS:
        text = path.read_text(encoding='utf-8')
        statements = split_sql_statements(text)
        assert statements, f'{path.name}: splitter produced no statements'
        for stmt in statements:
            assert '--' not in stmt, f'{path.name}: comment text leaked into a statement'
            assert 'DROP VIEW IF EXISTS' not in stmt, (
                f'{path.name}: comment-only migration line was parsed as a statement'
            )
        semicolon_count = len(re.findall(r';', re.sub(r'--.*', '', text)))
        assert len(statements) == semicolon_count, f'{path.name}: statement count does not match top-level semicolons'
