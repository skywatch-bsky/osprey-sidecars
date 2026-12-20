"""Live-ClickHouse verification of the sidecar init scripts (gh #17).

Gated: SKIPPED unless SIDECAR_INIT_INTEGRATION_CH_HOST is set. Point it at a
disposable FRESH ClickHouse server (never a production endpoint): the
fixture applies clickhouse-init/02..07 in order against fixed ``default.*``
object names, so the run mutates the target server. If the variable is set
but clickhouse_connect is not importable, this module FAILS instead of
silently skipping — run it with:

    uv run --with pytest --with 'clickhouse-connect[tzdata]' pytest tests/test_init_scripts_integration.py

The base table is created inline, mirroring the engine's
clickhouse-init/01-init.sql exactly (three columns; rule columns appear only
after the worker's sink extends the schema, which is what 05/06 now
pre-create). Statement application uses the shared comment-aware splitter,
because the scripts contain semicolons inside ``--`` comments. Refresh
barriers (``SYSTEM REFRESH VIEW`` + ``SYSTEM WAIT VIEW``, bounded timeout)
keep creation-time and explicit refreshes from racing the assertions. All
created objects are dropped on teardown.
"""

import os
import pathlib
import sys
from datetime import datetime, time, timedelta

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

INTEGRATION_HOST = os.environ.get('SIDECAR_INIT_INTEGRATION_CH_HOST')
REFRESH_WAIT_SECONDS = 120

pytestmark = pytest.mark.skipif(
    not INTEGRATION_HOST,
    reason='set SIDECAR_INIT_INTEGRATION_CH_HOST to run the init scripts against a disposable fresh ClickHouse',
)

if INTEGRATION_HOST:
    try:
        import clickhouse_connect
    except ImportError as exc:
        raise RuntimeError(
            'SIDECAR_INIT_INTEGRATION_CH_HOST is set but clickhouse_connect is not importable; '
            "run with: uv run --with pytest --with 'clickhouse-connect[tzdata]' pytest "
            'tests/test_init_scripts_integration.py'
        ) from exc

    from init_scripts import INIT_DIR, split_sql_statements

# Mirrors the engine's clickhouse-init/01-init.sql exactly.
BASE_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS default.osprey_execution_results (
    __action_id Int64,
    __timestamp DateTime64(3),
    __error_count Nullable(Int32)
) ENGINE = MergeTree()
ORDER BY (__action_id, __timestamp)
"""

URL_VIEW = 'url_cosharing_pairs_mv'
QUOTE_VIEW = 'quote_cosharing_pairs_mv'
URL_PAIRS = 'url_cosharing_pairs'
QUOTE_PAIRS = 'quote_cosharing_pairs'

# Views first, then their target tables, then the remaining sidecar tables
# and the fixture's own base table.
DROP_OBJECTS = [
    f'default.{URL_VIEW}',
    f'default.{QUOTE_VIEW}',
    f'default.{URL_PAIRS}',
    'default.url_cosharing_clusters',
    'default.url_cosharing_membership',
    'default.url_cosharing_runs',
    f'default.{QUOTE_PAIRS}',
    'default.quote_cosharing_clusters',
    'default.quote_cosharing_membership',
    'default.pds_signup_anomalies',
    'default.url_overdispersion_results',
    'default.account_entropy_results',
    'default.quote_overdispersion_results',
    'default.osprey_execution_results',
]

EXPECTED_OBJECTS = {
    'pds_signup_anomalies',
    'url_overdispersion_results',
    'account_entropy_results',
    'url_cosharing_pairs',
    'url_cosharing_clusters',
    'url_cosharing_membership',
    'url_cosharing_runs',
    'quote_cosharing_pairs',
    'quote_cosharing_clusters',
    'quote_cosharing_membership',
    'quote_overdispersion_results',
    URL_VIEW,
    QUOTE_VIEW,
}


def _connect():
    # send_receive_timeout bounds every command's HTTP round trip, including
    # the long-polling SYSTEM WAIT VIEW barrier (clickhouse-connect 1.x has
    # no per-command timeout).
    return clickhouse_connect.get_client(
        host=INTEGRATION_HOST,
        port=int(os.environ.get('SIDECAR_INIT_INTEGRATION_CH_PORT', '8123')),
        username=os.environ.get('SIDECAR_INIT_INTEGRATION_CH_USER', 'default'),
        password=os.environ.get('SIDECAR_INIT_INTEGRATION_CH_PASSWORD', ''),
        database='default',
        # Explicit per-request settings instead of relying on the in-file SET:
        # each command() may or may not share a server session (the driver
        # auto-generates a session id), and older servers gate the feature,
        # so the fixture carries the flag itself.
        settings={'allow_experimental_refreshable_materialized_view': 1},
        connect_timeout=REFRESH_WAIT_SECONDS,
        send_receive_timeout=REFRESH_WAIT_SECONDS,
    )


def _refresh_and_wait(client, view: str) -> None:
    client.command(f'SYSTEM REFRESH VIEW default.{view}')
    client.command(f'SYSTEM WAIT VIEW default.{view}')


def _server_yesterday(client) -> datetime:
    (day,) = client.query('SELECT yesterday()').result_rows[0]
    # Midday avoids date-boundary skew between client and server timezones.
    return datetime.combine(day, time(12, 0))


def _seed_url_rows(client, ts: datetime) -> None:
    """Three distinct DIDs sharing one URL on the same day: the >=3-sharer
    threshold is met, so the view computes C(3,2) = 3 pairs."""
    client.insert(
        table='osprey_execution_results',
        data=[
            (ts, f'did:plc:sharer{i}', 'app.bsky.feed.post', 'create', ['https://example.com/shared.gif'])
            for i in range(3)
        ],
        column_names=['__timestamp', 'UserId', 'Collection', 'OperationKind', 'FacetLinkList'],
    )


def _seed_quote_rows(client, ts: datetime) -> None:
    client.insert(
        table='osprey_execution_results',
        data=[
            (ts, f'did:plc:quoter{i}', 'app.bsky.feed.post', 'create', 'at://did:plc:t/app.bsky.feed.post/abc')
            for i in range(3)
        ],
        column_names=['__timestamp', 'UserId', 'Collection', 'OperationKind', 'PostEmbedRecordUri'],
    )


def _count(client, table: str) -> int:
    return int(client.query(f'SELECT count() FROM default.{table}').result_rows[0][0])


def _apply_init_scripts(client) -> None:
    """Apply 02..07 in order; any statement raising fails the fixture, which
    fails every test in this module (that IS the fresh-install check)."""
    client.command(BASE_TABLE_DDL)
    for path in sorted(INIT_DIR.glob('*.sql')):
        for stmt in split_sql_statements(path.read_text(encoding='utf-8')):
            client.command(stmt)


def _drop_objects(client) -> None:
    """Views first, then tables: makes the suite hermetic on a disposable
    server that already ran earlier init attempts."""
    for obj in DROP_OBJECTS:
        client.command(f'DROP TABLE IF EXISTS {obj}')


@pytest.fixture(scope='module')
def client():
    assert INTEGRATION_HOST is not None  # module-level pytestmark skips everything when unset
    client = _connect()
    _drop_objects(client)
    _apply_init_scripts(client)
    _refresh_and_wait(client, URL_VIEW)
    _refresh_and_wait(client, QUOTE_VIEW)
    yield client
    for obj in DROP_OBJECTS:
        client.command(f'DROP TABLE IF EXISTS {obj}')
    client.close()


@pytest.fixture(autouse=True)
def clean_pairs(client):
    # Start every behavioral test from empty pairs tables so the per-date
    # guard passes regardless of test order.
    client.command(f'TRUNCATE TABLE default.{URL_PAIRS}')
    client.command(f'TRUNCATE TABLE default.{QUOTE_PAIRS}')
    yield


def test_fresh_install_applies_all_scripts_and_creates_mvs(client) -> None:
    names = {row[0] for row in client.query("SELECT name FROM system.tables WHERE database = 'default'").result_rows}
    missing = EXPECTED_OBJECTS - names
    assert not missing, f'sidecar objects missing after init: {sorted(missing)}'


def test_rule_columns_exist_after_init(client) -> None:
    columns = {row[0]: row[1] for row in client.query('DESCRIBE TABLE default.osprey_execution_results').result_rows}
    assert columns['__action_id'] == 'Int64'
    assert columns['__timestamp'] == 'DateTime64(3)'
    assert columns['__error_count'] == 'Nullable(Int32)'
    assert columns['FacetLinkList'] == 'Array(String)'
    for column in ('Collection', 'OperationKind', 'UserId', 'PostEmbedRecordUri', 'PostEmbedRecordWithMediaUri'):
        assert columns[column] == 'Nullable(String)', column


def test_same_day_rerefresh_does_not_double(client) -> None:
    ts = _server_yesterday(client)
    _seed_url_rows(client, ts)
    _seed_quote_rows(client, ts)
    _refresh_and_wait(client, URL_VIEW)
    _refresh_and_wait(client, QUOTE_VIEW)
    url_rows = _count(client, URL_PAIRS)
    quote_rows = _count(client, QUOTE_PAIRS)
    assert url_rows == 3
    assert quote_rows == 3
    _refresh_and_wait(client, URL_VIEW)
    _refresh_and_wait(client, QUOTE_VIEW)
    assert _count(client, URL_PAIRS) == url_rows, 'per-date guard failed: re-refresh doubled url pairs'
    assert _count(client, QUOTE_PAIRS) == quote_rows, 'per-date guard failed: re-refresh doubled quote pairs'


def test_refresh_preserves_previous_day_pairs(client) -> None:
    ts = _server_yesterday(client)
    sentinel_date = (ts - timedelta(days=1)).date()  # two days ago, inside the 7-day TTL
    client.command(
        f"INSERT INTO default.{URL_PAIRS} VALUES "
        f"('{sentinel_date}', 'did:plc:sentinel-a', 'did:plc:sentinel-b', 1, 0.5, ['https://sentinel.example/x'])"
    )
    client.command(
        f"INSERT INTO default.{QUOTE_PAIRS} VALUES "
        f"('{sentinel_date}', 'did:plc:sentinel-a', 'did:plc:sentinel-b', 1, 0.5, ['at://did:plc:t/app.bsky.feed.post/s'])"
    )
    _seed_url_rows(client, ts)
    _seed_quote_rows(client, ts)
    _refresh_and_wait(client, URL_VIEW)
    _refresh_and_wait(client, QUOTE_VIEW)
    assert _count(client, URL_PAIRS) == 4, 'expected the sentinel plus the freshly computed pairs'
    assert _count(client, QUOTE_PAIRS) == 4, 'expected the sentinel plus the freshly computed pairs'
    (sentinels,) = client.query(
        f"SELECT count() FROM default.{URL_PAIRS} WHERE date = '{sentinel_date}'"
    ).result_rows[0]
    assert sentinels == 1, 'APPEND failed: the refresh discarded the previously written day'


def test_partial_day_recovery_rebuilds_yesterday(client) -> None:
    ts = _server_yesterday(client)
    client.command(
        f"INSERT INTO default.{URL_PAIRS} VALUES "
        f"('{ts.date()}', 'did:plc:partial-a', 'did:plc:partial-b', 1, 0.5, ['https://partial.example/x'])"
    )
    _refresh_and_wait(client, URL_VIEW)
    assert _count(client, URL_PAIRS) == 1, 'guard should skip the refresh while yesterday is partially populated'
    # Documented recovery: delete the partial day (synchronous mutation),
    # then refresh to recompute it.
    client.command(f'ALTER TABLE default.{URL_PAIRS} DELETE WHERE date = yesterday() SETTINGS mutations_sync = 1')
    _seed_url_rows(client, ts)
    _refresh_and_wait(client, URL_VIEW)
    assert _count(client, URL_PAIRS) == 3, 'recovery refresh should recompute the full day'
