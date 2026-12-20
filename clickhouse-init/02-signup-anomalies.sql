-- ClickHouse table for PDS signup anomaly detection results
-- Written by signup-anomaly sidecar container each analysis cycle

CREATE TABLE IF NOT EXISTS default.pds_signup_anomalies (
    run_timestamp DateTime64(3),
    granularity Enum8('daily' = 1, 'hourly' = 2),
    pds_host String,
    observed_count UInt64,
    distinct_accounts UInt64,
    expected_lambda Float64,
    p_value Float64,
    q_value Float64,
    is_anomaly UInt8,
    baseline_source Enum8('entity' = 1, 'population' = 2),
    baseline_days_available UInt16,
    sample_dids Array(String),
    rolling_mean Nullable(Float64),
    rolling_variance Nullable(Float64),
    dispersion_index Nullable(Float64)
) ENGINE = MergeTree()
ORDER BY (run_timestamp, granularity, pds_host);

ALTER TABLE default.pds_signup_anomalies ADD COLUMN IF NOT EXISTS q_value Float64 AFTER p_value;
