from dataclasses import astuple
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from exact_dup_classifier.config import ClickHouseConfig
from exact_dup_classifier.db import DDL, DecisionRow, ExactDupDb


class FakeClient:
    def __init__(self) -> None:
        self.calls = []
        self.rows = []

    def command(self, sql) -> None:
        self.calls.append(sql)

    def query(self, sql, **kwargs):
        self.calls.append((sql, kwargs))
        return SimpleNamespace(result_rows=self.rows)

    def insert(self, **kwargs) -> None:
        self.calls.append(kwargs)

    def close(self) -> None:
        self.calls.append('close')


def test_table_and_insert(episode) -> None:
    client = FakeClient()
    db = ExactDupDb(ClickHouseConfig(), client=client)
    db.ensure_table()
    assert client.calls == [DDL]
    assert 'ENGINE MergeTree ORDER BY (first_seen, user_did)' in DDL
    assert 'label_error Nullable(String)' in DDL
    assert 'sexual' not in DDL
    assert len(DecisionRow.__dataclass_fields__) == 14
    row = DecisionRow(
        episode.first_seen,
        episode.user_did,
        episode.handle,
        episode.text_hash,
        episode.text,
        120,
        episode.first_seen,
        'true_positive',
        0.96,
        0.9,
        0,
        1,
        None,
        '{}',
    )
    db.insert_decision(row)
    assert client.calls[-1]['data'] == [list(astuple(row))]
    assert client.calls[-1]['column_names'][0] == 'ts'
    assert client.calls[-1]['table'] == 'exact_dup_flood_jev_results'
    db.close()
    assert client.calls[-1] == 'close'


def test_fetch_and_watermark(episode, citations) -> None:
    client = FakeClient()
    db = ExactDupDb(ClickHouseConfig(), client=client)
    client.rows = [(None,)]
    assert db.watermark() is None
    client.rows = [(episode.first_seen,)]
    assert db.watermark() == episode.first_seen
    client.rows = [astuple(episode)]
    assert db.discover(episode.first_seen, 10) == [episode]
    assert client.calls[-1][1]['parameters']['watermark'] == episode.first_seen
    client.rows = [astuple(c) for c in citations]
    assert db.citations(episode, 3) == citations
    assert client.calls[-1][1]['parameters']['text'] == episode.text


def test_watermark_normalizes_naive_utc_to_aware(episode) -> None:
    client = FakeClient()
    db = ExactDupDb(ClickHouseConfig(), client=client)
    client.rows = [(episode.first_seen.replace(tzinfo=None),)]
    watermark = db.watermark()
    assert watermark is not None
    assert watermark.tzinfo is not None
    assert watermark.utcoffset() == timedelta(0)
    assert watermark == episode.first_seen


def test_watermark_converts_aware_to_utc() -> None:
    client = FakeClient()
    db = ExactDupDb(ClickHouseConfig(), client=client)
    aware = datetime(2026, 7, 10, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    client.rows = [(aware,)]
    watermark = db.watermark()
    assert watermark is not None
    assert watermark.tzinfo is not None
    assert watermark.utcoffset() == timedelta(0)
    assert watermark == aware.astimezone(UTC)


def test_discover_normalizes_naive_utc_fields(episode) -> None:
    client = FakeClient()
    db = ExactDupDb(ClickHouseConfig(), client=client)
    client.rows = [
        (
            episode.user_did,
            episode.handle,
            episode.text,
            episode.episode_rows,
            episode.first_seen.replace(tzinfo=None),
            episode.last_seen.replace(tzinfo=None),
            episode.uri_count,
            episode.account_created_at.replace(tzinfo=None),
            episode.account_age_seconds,
            episode.posts_count,
            episode.followers_count,
            episode.distinct_days,
        )
    ]
    fetched = db.discover(episode.first_seen, 10)[0]
    assert fetched.first_seen.tzinfo is not None
    assert fetched.first_seen == episode.first_seen
    assert fetched.last_seen == episode.last_seen
    assert fetched.account_created_at == episode.account_created_at


def test_discover_keeps_null_account_created_and_aware_instants(episode) -> None:
    client = FakeClient()
    db = ExactDupDb(ClickHouseConfig(), client=client)
    aware = datetime(2026, 7, 10, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    client.rows = [
        (
            episode.user_did,
            episode.handle,
            episode.text,
            episode.episode_rows,
            aware,
            aware + timedelta(hours=1),
            episode.uri_count,
            None,
            episode.account_age_seconds,
            episode.posts_count,
            episode.followers_count,
            episode.distinct_days,
        )
    ]
    fetched = db.discover(episode.first_seen, 10)[0]
    assert fetched.account_created_at is None
    assert fetched.first_seen == aware.astimezone(UTC)
    assert fetched.first_seen.utcoffset() == timedelta(0)
    assert fetched.last_seen == (aware + timedelta(hours=1)).astimezone(UTC)


def test_insert_decision_normalizes_naive_datetimes_regardless_of_host_tz(episode, monkeypatch) -> None:
    monkeypatch.setattr('clickhouse_connect.driver.tzutil.local_tz', ZoneInfo('America/New_York'))
    client = FakeClient()
    db = ExactDupDb(ClickHouseConfig(), client=client)
    row = DecisionRow(
        episode.first_seen.replace(tzinfo=None),
        episode.user_did,
        episode.handle,
        episode.text_hash,
        episode.text,
        120,
        episode.first_seen.replace(tzinfo=None),
        'true_positive',
        0.96,
        0.9,
        0,
        1,
        None,
        '{}',
    )
    db.insert_decision(row)
    data = client.calls[-1]['data'][0]
    assert data[0] == episode.first_seen and data[0].tzinfo is not None
    assert data[6] == episode.first_seen and data[6].tzinfo is not None


def test_insert_decision_preserves_aware_instants(episode) -> None:
    client = FakeClient()
    db = ExactDupDb(ClickHouseConfig(), client=client)
    row = DecisionRow(
        episode.first_seen,
        episode.user_did,
        episode.handle,
        episode.text_hash,
        episode.text,
        120,
        episode.first_seen,
        'true_positive',
        0.96,
        0.9,
        0,
        1,
        None,
        '{}',
    )
    db.insert_decision(row)
    data = client.calls[-1]['data'][0]
    assert data[0] == episode.first_seen and data[0].tzinfo is not None
    assert data[6] == episode.first_seen and data[6].tzinfo is not None


def test_client_created_without_response_compression() -> None:
    with patch('exact_dup_classifier.db.clickhouse_connect.get_client') as mock_get_client:
        ExactDupDb(ClickHouseConfig())
    assert mock_get_client.call_args.kwargs.get('compress') is False
