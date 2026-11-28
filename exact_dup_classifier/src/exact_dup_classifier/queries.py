# pattern: Functional Core
from datetime import datetime

TABLE = 'exact_dup_flood_jev_results'


def episode_query(watermark: datetime, limit: int) -> str:
    if limit <= 0:
        raise ValueError('limit must be positive')
    return f"""
SELECT UserId, any(Handle) AS Handle, PostTextCleaned,
       count() AS episode_rows, min(__timestamp) AS first_seen,
       max(__timestamp) AS last_seen, uniqExact(AtUri) AS uri_count,
       min(AccountCreatedAt) AS account_created_at,
       min(AccountAgeSeconds) AS account_age_seconds,
       any(PostsCount) AS posts_count, any(FollowersCount) AS followers_count,
       uniqExact(toDate(__timestamp)) AS distinct_days
FROM osprey_execution_results
WHERE ExactDuplicateFloodRule = 1 AND __timestamp >= {{watermark:DateTime64(3)}}
  AND (UserId, lower(hex(SHA256(PostTextCleaned)))) NOT IN (
    SELECT user_did, text_hash FROM {TABLE}
  )
GROUP BY UserId, PostTextCleaned
ORDER BY first_seen, UserId, PostTextCleaned
LIMIT {limit}
""".strip()


def citations_query(max_citations: int) -> str:
    if not 2 <= max_citations <= 3:
        raise ValueError('max_citations must be between 2 and 3')
    return f"""
WITH evidence AS (
 SELECT AtUri, any(PostText) AS PostText, min(__timestamp) AS seen
 FROM osprey_execution_results
 WHERE ExactDuplicateFloodRule = 1 AND UserId = {{did:String}}
   AND PostTextCleaned = {{text:String}}
   AND __timestamp >= {{first_seen:DateTime64(3)}}
   AND __timestamp <= {{last_seen:DateTime64(3)}}
 GROUP BY AtUri
), ranked AS (
 SELECT AtUri, PostText, row_number() OVER (ORDER BY seen, AtUri) AS rn,
        count() OVER () AS total FROM evidence
)
SELECT AtUri, substring(PostText, 1, 160) AS excerpt
FROM ranked
WHERE rn IN (1, total{', intDiv(total + 1, 2)' if max_citations == 3 else ''})
ORDER BY rn
LIMIT {max_citations}
""".strip()
