# pattern: Imperative Shell
from dataclasses import asdict, dataclass
from datetime import datetime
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
    """DB surface consumed by main.run_cycle; unit tests substitute in-memory fakes."""

    def watermark(self) -> datetime | None: ...

    def discover(self, watermark: datetime, limit: int) -> list[Episode]: ...

    def citations(self, episode: Episode, limit: int) -> tuple[Citation, ...]: ...

    def insert_decision(self, row: DecisionRow) -> None: ...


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
                # clickhouse-connect 1.13 can corrupt large multi-chunk zstd
                # responses from ClickHouse 24.1 during decompression. The Native
                # parser then raises UnicodeDecodeError on garbage bytes. Both
                # run on a Docker bridge, so uncompressed responses have
                # negligible network cost.
                compress=False,
            )
        )

    def ensure_table(self) -> None:
        self._client.command(DDL)

    def watermark(self) -> datetime | None:
        result = self._client.query(f'SELECT maxOrNull(first_seen) FROM {TABLE}')
        return result.result_rows[0][0]

    def discover(self, watermark: datetime, limit: int) -> list[Episode]:
        result = self._client.query(
            episode_query(watermark, limit), parameters={'watermark': watermark}, settings={'max_execution_time': 120}
        )
        return [Episode(*row) for row in result.result_rows]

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
        self._client.insert(table=TABLE, data=[list(values.values())], column_names=list(values))

    def close(self) -> None:
        self._client.close()
