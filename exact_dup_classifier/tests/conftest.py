from datetime import UTC, datetime, timedelta

import pytest

from exact_dup_classifier.classifier import Citation, Episode


@pytest.fixture
def episode() -> Episode:
    start = datetime(2026, 7, 10, tzinfo=UTC)
    return Episode(
        'did:plc:test',
        'test.example',
        'Read my work now!',
        120,
        start,
        start + timedelta(hours=3),
        110,
        start - timedelta(days=90),
        7776000,
        5000,
        12,
        1,
    )


@pytest.fixture
def citations(episode) -> tuple[Citation, ...]:
    return tuple(Citation(f'at://{episode.user_did}/app.bsky.feed.post/{i}', episode.text) for i in range(3))
