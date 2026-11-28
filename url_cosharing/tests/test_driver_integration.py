"""Driver-level verification of the clickhouse-connect 1.x round trip (Phase 3).

The mocked test_db.py suites never execute real driver serialization, so they
cannot catch behavioral drift in the 1.x driver — most importantly the pytz to
zoneinfo timezone move. This suite uses the real sync client against a scratch
table covering the ClickHouse types the sidecars consume (Date, DateTime64(3),
UInt64, String, Array(String)), inserts one row via client.insert, queries it
back via client.query, and asserts the Python value mappings.

Gated: SKIPPED unless URL_COSHARING_INTEGRATION_CH_HOST is set — same gate as
test_integration_clickhouse.py, so both driver-level suites share one host
variable and connection details follow the OSPREY_CLICKHOUSE_* env vars. The
scratch table is dropped after the run. A skip here is unexecuted driver
coverage, never a pass.
"""

import os
from datetime import date, datetime, timedelta

import pytest

pytest.importorskip('clickhouse_connect')

import clickhouse_connect  # noqa: E402

INTEGRATION_HOST = os.environ.get('URL_COSHARING_INTEGRATION_CH_HOST')
SCRATCH_TABLE = 'url_cosharing_driver_it'

pytestmark = pytest.mark.skipif(
    not INTEGRATION_HOST,
    reason='set URL_COSHARING_INTEGRATION_CH_HOST to run the clickhouse-connect 1.x driver roundtrip',
)


def test_driver_roundtrip_representative_types() -> None:
    database = os.environ.get('OSPREY_CLICKHOUSE_DB', 'default')
    qualified = f'{database}.{SCRATCH_TABLE}'
    client = clickhouse_connect.get_client(
        host=INTEGRATION_HOST,
        port=int(os.environ.get('OSPREY_CLICKHOUSE_PORT', '8123')),
        username=os.environ.get('OSPREY_CLICKHOUSE_USER', 'default'),
        password=os.environ.get('OSPREY_CLICKHOUSE_PASSWORD', 'clickhouse'),
        database=database,
    )
    try:
        client.command(f'DROP TABLE IF EXISTS {qualified}')
        client.command(f"""
            CREATE TABLE {qualified} (
                run_date Date,
                event_ts DateTime64(3, 'UTC'),
                share_count UInt64,
                url String,
                members Array(String)
            )
            ENGINE = MergeTree()
            ORDER BY run_date
        """)

        client.insert(
            table=SCRATCH_TABLE,
            data=[
                [
                    date(2026, 11, 28),
                    datetime(2026, 11, 28, 10, 30, 15, 123000),
                    42,
                    'https://example.com/page',
                    ['did:plc:aaaaaaaaaaaaaaaaaaaaaaaa', 'did:plc:bbbbbbbbbbbbbbbbbbbbbbbb'],
                ]
            ],
            column_names=['run_date', 'event_ts', 'share_count', 'url', 'members'],
        )

        result = client.query(f'SELECT run_date, event_ts, share_count, url, members FROM {qualified}')
        assert len(result.result_rows) == 1
        row = result.result_rows[0]

        # Date -> datetime.date
        assert row[0] == date(2026, 11, 28)

        # DateTime64(3, 'UTC') -> tz-naive datetime holding the UTC wall time.
        # 1.x maps timezones via zoneinfo; if a driver release starts returning
        # aware datetimes this equality fails by design and db.py row mappings
        # must be adapted rather than pinning the old shape silently.
        event_ts = row[1]
        assert isinstance(event_ts, datetime)
        assert event_ts == datetime(2026, 11, 28, 10, 30, 15, 123000)
        assert event_ts.utcoffset() in (None, timedelta(0))

        # UInt64 -> int
        assert row[2] == 42
        assert isinstance(row[2], int)

        # String -> str
        assert row[3] == 'https://example.com/page'

        # Array(String) -> list[str]
        assert list(row[4]) == ['did:plc:aaaaaaaaaaaaaaaaaaaaaaaa', 'did:plc:bbbbbbbbbbbbbbbbbbbbbbbb']
    finally:
        client.command(f'DROP TABLE IF EXISTS {qualified}')
        client.close()
