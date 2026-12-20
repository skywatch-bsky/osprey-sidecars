#!/usr/bin/env bash
# Daily calibration check for the statistical sidecars.
#
# Runs heuristic ClickHouse checks and writes a dated report. The checks do not
# reproduce every query in docs/calibration.md. WARN thresholds are operational
# starting points, not validated health guarantees. The script exits non-zero
# when a WARN appears so cron output surfaces it.
#
# Usage: sidecar_calibration_check.sh [report_dir]
# Requires: docker (with the clickhouse container running).

set -euo pipefail

REPORT_DIR="${1:-/var/log/skywatch-calibration}"
CLICKHOUSE_CONTAINER="${CLICKHOUSE_CONTAINER:-clickhouse}"

mkdir -p "$REPORT_DIR"
REPORT_FILE="$REPORT_DIR/calibration-$(date +%Y-%m-%d).txt"

run_queries() {
    docker exec -i "$CLICKHOUSE_CONTAINER" clickhouse-client --multiquery <<'SQL'
SELECT '== Freshness (flags sidecars that have stopped writing) ==' FORMAT TSVRaw;
SELECT tbl,
       latest,
       age_min,
       if(age_min > threshold_min, 'WARN', 'OK') AS status
FROM (
    SELECT 'pds_signup_anomalies' AS tbl, max(run_timestamp) AS latest,
           dateDiff('minute', max(run_timestamp), now()) AS age_min, 150 AS threshold_min
    FROM pds_signup_anomalies
    UNION ALL
    SELECT 'url_overdispersion_results', max(run_timestamp),
           dateDiff('minute', max(run_timestamp), now()), 60
    FROM url_overdispersion_results
    UNION ALL
    SELECT 'quote_overdispersion_results', max(run_timestamp),
           dateDiff('minute', max(run_timestamp), now()), 60
    FROM quote_overdispersion_results
    UNION ALL
    SELECT 'account_entropy_results', max(run_timestamp),
           dateDiff('minute', max(run_timestamp), now()), 150
    FROM account_entropy_results
    UNION ALL
    SELECT 'url_cosharing_clusters', toDateTime(max(run_date)),
           dateDiff('minute', toDateTime(max(run_date)), now()), 2880
    FROM url_cosharing_clusters
    UNION ALL
    SELECT 'quote_cosharing_clusters', toDateTime(max(run_date)),
           dateDiff('minute', toDateTime(max(run_date)), now()), 2880
    FROM quote_cosharing_clusters
)
ORDER BY tbl FORMAT PrettyCompactMonoBlock;

SELECT '== Count-test sidecars: flag rate / q-saturation / NB-proxy share (last 24h) ==' FORMAT TSVRaw;
-- nb_proxy_pct approximates NB branch engagement from stored columns.
-- Do not enforce a numeric band on this column.
SELECT sidecar, granularity, total, flagged, flag_rate_pct, q_saturated_pct, nb_proxy_pct, entity_pct,
       multiIf(total >= 50 AND flag_rate_pct > 10, 'WARN flag rate > 10%',
               total >= 50 AND q_saturated_pct > 90, 'WARN q-values saturated',
               'OK') AS status
FROM (
    SELECT 'signup' AS sidecar,
           toString(granularity) AS granularity,
           count() AS total,
           countIf(is_anomaly = 1) AS flagged,
           round(countIf(is_anomaly = 1) / count() * 100, 2) AS flag_rate_pct,
           round(countIf(q_value >= 0.999) / count() * 100, 1) AS q_saturated_pct,
           round(countIf(dispersion_index > 1.0) / count() * 100, 1) AS nb_proxy_pct,
           round(countIf(baseline_source = 'entity') / count() * 100, 1) AS entity_pct
    FROM pds_signup_anomalies
    WHERE run_timestamp >= now() - INTERVAL 24 HOUR
    GROUP BY granularity
    UNION ALL
    SELECT 'url_overdispersion',
           toString(granularity),
           count(),
           countIf(is_anomaly = 1),
           round(countIf(is_anomaly = 1) / count() * 100, 2),
           round(countIf(volume_q_value >= 0.999 AND density_q_value >= 0.999) / count() * 100, 1),
           round(countIf(rolling_volume_variance > rolling_volume_median) / count() * 100, 1),
           round(countIf(baseline_source = 'entity') / count() * 100, 1)
    FROM url_overdispersion_results
    WHERE run_timestamp >= now() - INTERVAL 24 HOUR
    GROUP BY granularity
    UNION ALL
    SELECT 'quote_overdispersion',
           toString(granularity),
           count(),
           countIf(is_anomaly = 1),
           round(countIf(is_anomaly = 1) / count() * 100, 2),
           round(countIf(volume_q_value >= 0.999 AND density_q_value >= 0.999) / count() * 100, 1),
           round(countIf(rolling_volume_variance > rolling_volume_median) / count() * 100, 1),
           round(countIf(baseline_source = 'entity') / count() * 100, 1)
    FROM quote_overdispersion_results
    WHERE run_timestamp >= now() - INTERVAL 24 HOUR
    GROUP BY granularity
)
ORDER BY sidecar, granularity FORMAT PrettyCompactMonoBlock;

SELECT '== Account entropy: bot rate and flag attribution (last 24h) ==' FORMAT TSVRaw;
SELECT total, bot_flagged, bot_rate_pct, interval_only_pct, cv_only_pct, both_pct,
       multiIf(bot_rate_pct > 5, 'WARN bot rate > 5%',
               bot_flagged >= 50 AND interval_only_pct > 80, 'WARN single signal > 80% of flags',
               'OK') AS status
FROM (
    SELECT count() AS total,
           countIf(is_bot_like = 1) AS bot_flagged,
           round(countIf(is_bot_like = 1) / count() * 100, 2) AS bot_rate_pct,
           round(countIf(is_bot_like = 1 AND interval_flag = 1 AND cv_flag = 0)
                 / greatest(countIf(is_bot_like = 1), 1) * 100, 1) AS interval_only_pct,
           round(countIf(is_bot_like = 1 AND cv_flag = 1 AND interval_flag = 0)
                 / greatest(countIf(is_bot_like = 1), 1) * 100, 1) AS cv_only_pct,
           round(countIf(is_bot_like = 1 AND interval_flag = 1 AND cv_flag = 1)
                 / greatest(countIf(is_bot_like = 1), 1) * 100, 1) AS both_pct
    FROM account_entropy_results
    WHERE run_timestamp >= now() - INTERVAL 24 HOUR
) FORMAT PrettyCompactMonoBlock;

SELECT '== Co-sharing clusters: size distribution (latest run_date) ==' FORMAT TSVRaw;
SELECT sidecar, run_date, clusters, max_size, avg_size, large_gt100, avg_total_weight,
       multiIf(max_size > 500, 'WARN giant component (> 500 members)',
               clusters > 0 AND large_gt100 / clusters > 0.10, 'WARN > 10% large clusters',
               'OK') AS status
FROM (
    SELECT 'url' AS sidecar, run_date, count() AS clusters,
           max(member_count) AS max_size, round(avg(member_count), 1) AS avg_size,
           countIf(member_count > 100) AS large_gt100,
           round(avg(total_weight), 1) AS avg_total_weight
    FROM url_cosharing_clusters
    WHERE run_date = (SELECT max(run_date) FROM url_cosharing_clusters)
    GROUP BY run_date
    UNION ALL
    SELECT 'quote', run_date, count(), max(member_count), round(avg(member_count), 1),
           countIf(member_count > 100), round(avg(total_weight), 1)
    FROM quote_cosharing_clusters
    WHERE run_date = (SELECT max(run_date) FROM quote_cosharing_clusters)
    GROUP BY run_date
)
ORDER BY sidecar FORMAT PrettyCompactMonoBlock;

SELECT '== Co-sharing evolution mix (last 7 days; continuation should dominate after day 2) ==' FORMAT TSVRaw;
SELECT sidecar, run_date, evolution_type, event_count, pct_of_day
FROM (
    SELECT 'url' AS sidecar, run_date, toString(evolution_type) AS evolution_type,
           count() AS event_count,
           round(count() / sum(count()) OVER (PARTITION BY run_date) * 100, 1) AS pct_of_day
    FROM url_cosharing_clusters
    WHERE run_date >= today() - 7
    GROUP BY run_date, evolution_type
    UNION ALL
    SELECT 'quote', run_date, toString(evolution_type), count(),
           round(count() / sum(count()) OVER (PARTITION BY run_date) * 100, 1)
    FROM quote_cosharing_clusters
    WHERE run_date >= today() - 7
    GROUP BY run_date, evolution_type
)
ORDER BY sidecar, run_date DESC, pct_of_day DESC FORMAT PrettyCompactMonoBlock;

SELECT '== Newman weights (yesterday; URL pairs are legacy and not consumed by the sidecar) ==' FORMAT TSVRaw;
SELECT sidecar, pairs, zero_newman, newman_gt_raw, avg_newman,
       multiIf(pairs = 0, 'WARN no pairs written for yesterday',
               zero_newman > 0 OR newman_gt_raw > 0, 'WARN newman weights invalid',
               'OK') AS status
FROM (
    SELECT 'url' AS sidecar, count() AS pairs,
           countIf(newman_weight <= 0) AS zero_newman,
           countIf(newman_weight > weight) AS newman_gt_raw,
           round(avg(newman_weight), 3) AS avg_newman
    FROM url_cosharing_pairs WHERE date = yesterday()
    UNION ALL
    SELECT 'quote', count(), countIf(newman_weight <= 0), countIf(newman_weight > weight),
           round(avg(newman_weight), 3)
    FROM quote_cosharing_pairs WHERE date = yesterday()
)
ORDER BY sidecar FORMAT PrettyCompactMonoBlock;
SQL
}

{
    echo "Sidecar calibration report generated $(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    echo "Playbook: osprey-sidecars/docs/calibration.md"
    echo
    run_queries
} > "$REPORT_FILE" 2>&1

WARN_COUNT=$(grep -c 'WARN' "$REPORT_FILE" || true)
echo "report written to $REPORT_FILE (${WARN_COUNT} warnings)"
if [ "$WARN_COUNT" -gt 0 ]; then
    grep 'WARN' "$REPORT_FILE"
    exit 1
fi
