from dataclasses import astuple
from types import SimpleNamespace
from unittest.mock import patch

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


def test_client_created_without_response_compression() -> None:
    """clickhouse-connect 1.13 can corrupt large multi-chunk zstd responses from ClickHouse 24.1.
    The Native parser raises UnicodeDecodeError on garbage bytes. Both run on a Docker bridge, so
    uncompressed responses have negligible network cost."""
    with patch('exact_dup_classifier.db.clickhouse_connect.get_client') as mock_get_client:
        ExactDupDb(ClickHouseConfig())
    assert mock_get_client.call_args.kwargs.get('compress') is False
