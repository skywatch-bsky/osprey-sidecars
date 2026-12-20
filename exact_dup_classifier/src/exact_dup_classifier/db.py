# pattern: Imperative Shell
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

import clickhouse_connect

from exact_dup_classifier.classifier import Citation, Episode
from exact_dup_classifier.config import ClickHouseConfig
from exact_dup_classifier.queries import TABLE, citations_query, episode_query

DDL = f"""CREATE TABLE IF NOT EXISTS {TABLE} (
 ts DateTime64(3), user_did String, handle String, text_hash String, text_sample String,
 episode_rows UInt64, first_seen DateTime64(3), classification LowCardinality(String),
 p_true_positive Float64, confidence Float64,
 auto_labeled UInt8, dry_run UInt8, label_error Nullable(String), decision_json String
) ENGINE MergeTree ORDER BY (first_seen, user_did)"""


@dataclass(frozen=True)
class DecisionRow:
    ts: datetime
    user_did: str
    handle: str
    text_hash: str
    text_sample: str
    episode_rows: int
    first_seen: datetime
    classification: str
    p_true_positive: float
    confidence: float
    auto_labeled: int
    dry_run: int
    label_error: str | None
    decision_json: str


class ExactDupDbLike(Protocol):
    """Database interface for episode discovery and decision storage."""

    def watermark(self) -> datetime | None: ...

    def discover(self, watermark: datetime, limit: int) -> list[Episode]: ...

    def citations(self, episode: Episode, limit: int) -> tuple[Citation, ...]: ...

    def insert_decision(self, row: DecisionRow) -> None: ...


def _as_aware_utc(value: datetime) -> datetime:
    """Convert a ClickHouse datetime to timezone-aware UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _episode_from_row(row: Sequence[Any]) -> Episode:
    """Build an Episode with timezone-aware UTC datetimes."""
    user_did, handle, text, episode_rows, first_seen, last_seen, uri_count, account_created_at, *counts = row
    return Episode(
        user_did,
        handle,
        text,
        episode_rows,
        _as_aware_utc(first_seen),
        _as_aware_utc(last_seen),
        uri_count,
        _as_aware_utc(account_created_at) if account_created_at is not None else None,
        *counts,
    )


class ExactDupDb:
    def __init__(self, config: ClickHouseConfig, *, client: Any = None) -> None:
        self._client = (
            client
            if client is not None
            else clickhouse_connect.get_client(
                host=config.host,
                port=config.port,
                username=config.user,
                password=config.password,
                database=config.database,
                compress=False,
            )
        )

    def ensure_table(self) -> None:
        self._client.command(DDL)

    def watermark(self) -> datetime | None:
        result = self._client.query(f'SELECT maxOrNull(first_seen) FROM {TABLE}')
        value = result.result_rows[0][0]
        return _as_aware_utc(value) if value is not None else None

    def discover(self, watermark: datetime, limit: int) -> list[Episode]:
        result = self._client.query(
            episode_query(watermark, limit), parameters={'watermark': watermark}, settings={'max_execution_time': 120}
        )
        return [_episode_from_row(row) for row in result.result_rows]

    def citations(self, episode: Episode, limit: int) -> tuple[Citation, ...]:
        result = self._client.query(
            citations_query(limit),
            parameters={
                'did': episode.user_did,
                'text': episode.text,
                'first_seen': episode.first_seen,
                'last_seen': episode.last_seen,
            },
            settings={'max_execution_time': 120},
        )
        return tuple(Citation(*row) for row in result.result_rows)

    def insert_decision(self, row: DecisionRow) -> None:
        values = asdict(row)
        values['ts'] = _as_aware_utc(values['ts'])
        values['first_seen'] = _as_aware_utc(values['first_seen'])
        self._client.insert(table=TABLE, data=[list(values.values())], column_names=list(values))

    def close(self) -> None:
        self._client.close()
