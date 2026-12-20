-- URL co-sharing graph tables and pair generation view

SET allow_experimental_refreshable_materialized_view = 1;

-- Table 1: url_cosharing_pairs
-- Populated by scheduled materialized view, TTL 7 days
CREATE TABLE IF NOT EXISTS default.url_cosharing_pairs (
    date Date,
    account_a String,
    account_b String,
    weight UInt32,
    newman_weight Float64,
    shared_urls Array(String)
) ENGINE = MergeTree()
ORDER BY (date, account_a, account_b)
TTL date + INTERVAL 7 DAY DELETE;

-- Table 2: url_cosharing_clusters
-- Populated by Python sidecar, no TTL
CREATE TABLE IF NOT EXISTS default.url_cosharing_clusters (
    run_date Date,
    cluster_id String,
    member_count UInt32,
    total_edges UInt32,
    total_weight UInt32,
    unique_urls UInt32,
    temporal_spread_hours Float64,
    mean_posting_interval_seconds Float64,
    sample_dids Array(String),
    sample_urls Array(String),
    resolution_parameter Float64,
    evolution_type Enum8('birth' = 1, 'death' = 2, 'continuation' = 3, 'merge' = 4, 'split' = 5),
    predecessor_cluster_ids Array(String),
    jaccard_score Float64,
    mean_edge_similarity Float64,
    subgraph_density Float64
) ENGINE = MergeTree()
ORDER BY (run_date, cluster_id);

-- Migration for existing deployments (idempotent; fresh installs already get
-- these columns from CREATE TABLE above). Added for the density-dismantling
-- methodology: mean cosine similarity over intra-cluster edges, and the edge
-- density of the cluster's surviving subgraph.
ALTER TABLE default.url_cosharing_clusters ADD COLUMN IF NOT EXISTS mean_edge_similarity Float64 AFTER jaccard_score;
ALTER TABLE default.url_cosharing_clusters ADD COLUMN IF NOT EXISTS subgraph_density Float64 AFTER mean_edge_similarity;

-- Table 3: url_cosharing_membership
-- Populated by Python sidecar, TTL 7 days
CREATE TABLE IF NOT EXISTS default.url_cosharing_membership (
    run_date Date,
    cluster_id String,
    did String
) ENGINE = MergeTree()
ORDER BY (run_date, cluster_id, did)
TTL run_date + INTERVAL 7 DAY DELETE;

-- Table 4: url_cosharing_runs
-- One row per sidecar run: observability metadata for the density-dismantling
-- pipeline (filter-stage counts, chosen thresholds, guardrail outcomes).
-- Populated by the Python sidecar, no TTL.
CREATE TABLE IF NOT EXISTS default.url_cosharing_runs (
    run_date Date,
    window_days UInt8,
    accounts_raw UInt64,          -- before activity filter
    accounts_eligible UInt64,     -- after activity + df filters
    urls_eligible UInt64,
    graph_edges UInt64,
    edge_quantile Float64,        -- 0 when no knee selected
    centrality_quantile Float64,
    min_component_density Float64,
    knee_found Bool,
    guardrail_triggered Bool,
    flagged_accounts UInt64,
    cluster_count UInt32,
    -- Exclusion audit (gh #4): counts of applied entries, the applied
    -- revision hash, and the share rows the exclusions suppressed.
    excluded_domains_count UInt32,
    excluded_dids_count UInt32,
    exclusions_hash String,
    excluded_shares_suppressed UInt64
) ENGINE = MergeTree()
ORDER BY run_date;

-- Migration for existing deployments (idempotent; fresh installs already get
-- these columns from CREATE TABLE above). Added for the exclusions feature:
-- without them the sidecar's run-metadata insert fails with "Unrecognized
-- column 'excluded_domains_count'".
ALTER TABLE default.url_cosharing_runs ADD COLUMN IF NOT EXISTS excluded_domains_count UInt32 AFTER cluster_count;
ALTER TABLE default.url_cosharing_runs ADD COLUMN IF NOT EXISTS excluded_dids_count UInt32 AFTER excluded_domains_count;
ALTER TABLE default.url_cosharing_runs ADD COLUMN IF NOT EXISTS exclusions_hash String AFTER excluded_dids_count;
ALTER TABLE default.url_cosharing_runs ADD COLUMN IF NOT EXISTS excluded_shares_suppressed UInt64 AFTER exclusions_hash;

-- MIGRATION (existing deployments only — run manually, once, before re-applying this file):
--   DROP VIEW IF EXISTS default.url_cosharing_pairs_mv;
--   DROP TABLE IF EXISTS default.url_cosharing_pairs;
-- The pairs table has a 7-day TTL, so at most 7 days of pair history is lost;
-- clusters and membership tables are not touched by this migration.

-- Materialized view for daily pair generation
-- Uses REFRESH EVERY 1 DAY with APPEND to run the full SELECT once daily and append results
-- This is experimental in ClickHouse 24.1 but production-ready in 24.10+
-- The view populates url_cosharing_pairs with daily pair data
-- Pair generation logic:
--   1. For each URL on yesterday, collect distinct accounts that shared it
--   2. Filter to URLs shared by >= 3 accounts
--   3. Generate all unique pairs (a, b) where a < b using self-join with WHERE clause
--   4. Aggregate pairs to get weight, newman_weight and shared_urls per pair per day
--      newman_weight = sum(1 / (k_url - 1)) over co-shared URLs (Newman 2001
--      collaboration weighting), where k_url is the number of accounts sharing
--      that URL that day; k_url >= 3 is guaranteed by the HAVING clause
CREATE MATERIALIZED VIEW IF NOT EXISTS default.url_cosharing_pairs_mv
REFRESH EVERY 1 DAY
TO default.url_cosharing_pairs
AS
WITH url_sharers AS (
    SELECT
        toDate(__timestamp) AS date,
        arrayJoin(FacetLinkList) AS url,
        UserId AS did
    FROM default.osprey_execution_results
    WHERE Collection = 'app.bsky.feed.post'
      AND OperationKind = 'create'
      AND toDate(__timestamp) = yesterday()
      AND length(FacetLinkList) > 0
    GROUP BY date, url, did
),
qualifying_urls AS (
    SELECT
        date,
        url,
        groupArray(did) AS sharers
    FROM url_sharers
    GROUP BY date, url
    HAVING length(sharers) >= 3
),
sharers_expanded AS (
    SELECT
        q.date,
        q.url,
        arrayJoin(q.sharers) AS did,
        length(q.sharers) AS k_url
    FROM qualifying_urls q
)
SELECT
    s1.date,
    s1.did AS account_a,
    s2.did AS account_b,
    count() AS weight,
    sum(1.0 / (s1.k_url - 1)) AS newman_weight,
    groupArray(DISTINCT s1.url) AS shared_urls
FROM sharers_expanded s1
INNER JOIN sharers_expanded s2
  ON s1.date = s2.date
  AND s1.url = s2.url
WHERE s1.did < s2.did
GROUP BY s1.date, account_a, account_b;
