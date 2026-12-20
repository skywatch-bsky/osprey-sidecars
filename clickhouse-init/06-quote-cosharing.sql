-- Quote post co-sharing graph tables and pair generation view

SET allow_experimental_refreshable_materialized_view = 1;

-- The materialized view below reads rule columns of osprey_execution_results
-- that the engine's clickhouse-init/01-init.sql does not create: rule columns
-- appear only after the worker's ClickhouseExecutionResultsSink extends the
-- schema post-boot (types follow its inference: strings -> Nullable(String),
-- lists -> Array(String)). Pre-creating them here lets the view apply on a
-- fresh volume; the sink DESCRIBEs the table and treats these columns as
-- known, so inserts fill them exactly as if the sink had added them. These
-- ALTERs require osprey_execution_results to exist (the engine's
-- clickhouse-init/01-init.sql runs first) and are no-ops on existing
-- deployments.
ALTER TABLE default.osprey_execution_results ADD COLUMN IF NOT EXISTS `PostEmbedRecordUri` Nullable(String);
ALTER TABLE default.osprey_execution_results ADD COLUMN IF NOT EXISTS `PostEmbedRecordWithMediaUri` Nullable(String);
ALTER TABLE default.osprey_execution_results ADD COLUMN IF NOT EXISTS `Collection` Nullable(String);
ALTER TABLE default.osprey_execution_results ADD COLUMN IF NOT EXISTS `OperationKind` Nullable(String);
ALTER TABLE default.osprey_execution_results ADD COLUMN IF NOT EXISTS `UserId` Nullable(String);

-- Table 1: quote_cosharing_pairs
-- Populated by the materialized view below: each daily refresh appends
-- yesterday's pairs, so the 7-day TTL keeps a rolling 7-day history, and the
-- view's per-date guard makes a same-day re-refresh a no-op.
CREATE TABLE IF NOT EXISTS default.quote_cosharing_pairs (
    date Date,
    account_a String,
    account_b String,
    weight UInt32,
    newman_weight Float64,
    shared_uris Array(String)
) ENGINE = MergeTree()
ORDER BY (date, account_a, account_b)
TTL date + INTERVAL 7 DAY DELETE;

-- Table 2: quote_cosharing_clusters
-- Populated by Python sidecar, no TTL
CREATE TABLE IF NOT EXISTS default.quote_cosharing_clusters (
    run_date Date,
    cluster_id String,
    member_count UInt32,
    total_edges UInt32,
    total_weight UInt32,
    unique_uris UInt32,
    temporal_spread_hours Float64,
    mean_posting_interval_seconds Float64,
    sample_dids Array(String),
    sample_uris Array(String),
    resolution_parameter Float64,
    evolution_type Enum8('birth' = 1, 'death' = 2, 'continuation' = 3, 'merge' = 4, 'split' = 5),
    predecessor_cluster_ids Array(String),
    jaccard_score Float64
) ENGINE = MergeTree()
ORDER BY (run_date, cluster_id);

-- Table 3: quote_cosharing_membership
-- Populated by Python sidecar, TTL 7 days
CREATE TABLE IF NOT EXISTS default.quote_cosharing_membership (
    run_date Date,
    cluster_id String,
    did String
) ENGINE = MergeTree()
ORDER BY (run_date, cluster_id, did)
TTL run_date + INTERVAL 7 DAY DELETE;

-- MIGRATION (existing deployments only — run manually, once, before re-applying this file):
--   DROP VIEW IF EXISTS default.quote_cosharing_pairs_mv;
--   DROP TABLE IF EXISTS default.quote_cosharing_pairs;
-- The pairs table has a 7-day TTL, so at most 7 days of pair history is lost;
-- clusters and membership tables are not touched by this migration.

-- Materialized view for daily pair generation
-- REFRESH EVERY 1 DAY APPEND runs the full SELECT once daily and appends the
-- computed pairs to quote_cosharing_pairs, preserving previously written days
-- (without APPEND each refresh would replace the table's contents,
-- collapsing the intended 7-day rolling history to a single day). The WHERE
-- guard yesterday() NOT IN (SELECT ... date ...) makes a same-day re-refresh
-- a no-op instead of doubling the day's rows. APPEND and SYSTEM WAIT VIEW
-- require ClickHouse 24.9+; the deployment engine pins 26.8, where this
-- file was verified end-to-end (26.8.71). The SET above keeps the
-- refreshable-MV feature flag set for 24.9-era servers that still gate it.
-- The view populates quote_cosharing_pairs with daily pair data
-- Pair generation logic:
--   1. For each quoted URI on yesterday, collect distinct accounts that quoted it
--   2. Filter to URIs quoted by >= 3 accounts
--   3. Generate all unique pairs (a, b) where a < b using self-join with WHERE clause
--   4. Aggregate pairs to get weight, newman_weight and shared_uris per pair per day
--      newman_weight = sum(1 / (k_uri - 1)) over co-quoted URIs (Newman 2001
--      collaboration weighting), where k_uri is the number of accounts quoting
--      that URI that day; k_uri >= 3 is guaranteed by the HAVING clause
CREATE MATERIALIZED VIEW IF NOT EXISTS default.quote_cosharing_pairs_mv
REFRESH EVERY 1 DAY APPEND
TO default.quote_cosharing_pairs
AS
WITH uri_quoters AS (
    SELECT
        toDate(__timestamp) AS date,
        if(PostEmbedRecordUri != '', PostEmbedRecordUri, PostEmbedRecordWithMediaUri) AS quoted_uri,
        UserId AS did
    FROM default.osprey_execution_results
    WHERE Collection = 'app.bsky.feed.post'
      AND OperationKind = 'create'
      AND toDate(__timestamp) = yesterday()
      AND (PostEmbedRecordUri != '' OR PostEmbedRecordWithMediaUri != '')
    GROUP BY date, quoted_uri, did
),
qualifying_uris AS (
    SELECT
        date,
        quoted_uri,
        groupArray(did) AS quoters
    FROM uri_quoters
    GROUP BY date, quoted_uri
    HAVING length(quoters) >= 3
),
quoters_expanded AS (
    SELECT
        q.date,
        q.quoted_uri,
        arrayJoin(q.quoters) AS did,
        length(q.quoters) AS k_uri
    FROM qualifying_uris q
)
SELECT
    s1.date,
    s1.did AS account_a,
    s2.did AS account_b,
    count() AS weight,
    sum(1.0 / (s1.k_uri - 1)) AS newman_weight,
    groupArray(DISTINCT s1.quoted_uri) AS shared_uris
FROM quoters_expanded s1
INNER JOIN quoters_expanded s2
  ON s1.date = s2.date
  AND s1.quoted_uri = s2.quoted_uri
WHERE s1.did < s2.did
  -- Per-date guard: skip days already present in the pairs table so a
  -- same-day re-refresh appends nothing (a refreshable view's SELECT reads
  -- the target table's pre-refresh state).
  AND yesterday() NOT IN (SELECT DISTINCT date FROM default.quote_cosharing_pairs)
GROUP BY s1.date, account_a, account_b;
