import pytest

from exact_dup_classifier.queries import citations_query, episode_query


def test_discovery(episode) -> None:
    sql = episode_query(episode.first_seen, 10)
    for clause in [
        'ExactDuplicateFloodRule = 1',
        '__timestamp >= {watermark:DateTime64(3)}',
        'GROUP BY UserId, PostTextCleaned',
        'NOT IN',
        'SELECT user_did, text_hash',
        'SHA256(PostTextCleaned)',
        'count() AS episode_rows',
        'min(__timestamp) AS first_seen',
        'max(__timestamp) AS last_seen',
        'uniqExact(AtUri)',
        'min(AccountCreatedAt)',
        'min(AccountAgeSeconds)',
        'any(PostsCount)',
        'any(FollowersCount)',
        'LIMIT 10',
    ]:
        assert clause in sql


@pytest.mark.parametrize('limit', [2, 3])
def test_citations_parameterized(limit) -> None:
    sql = citations_query(limit)
    assert '{did:String}' in sql and '{text:String}' in sql
    assert 'substring(PostText, 1, 160)' in sql
    assert 'GROUP BY AtUri' in sql
    assert 'row_number()' in sql
    assert f'LIMIT {limit}' in sql
    assert ('intDiv(total + 1, 2)' in sql) is (limit == 3)


def test_invalid_limits(episode) -> None:
    with pytest.raises(ValueError):
        episode_query(episode.first_seen, 0)
    with pytest.raises(ValueError):
        citations_query(1)
