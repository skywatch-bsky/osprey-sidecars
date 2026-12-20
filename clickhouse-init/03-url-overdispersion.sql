CREATE TABLE IF NOT EXISTS default.url_overdispersion_results (
    run_timestamp DateTime64(3),
    granularity Enum8('hourly' = 1, 'daily' = 2),
    domain String,
    bucket_start DateTime64(3),
    total_shares UInt64,
    unique_sharers UInt64,
    sharer_density Float64,
    expected_volume_lambda Float64,
    expected_density_lambda Float64,
    rolling_volume_median Nullable(Float64),
    rolling_volume_variance Nullable(Float64),
    rolling_density_mean Nullable(Float64),
    rolling_density_variance Nullable(Float64),
    volume_p_value Float64,
    volume_q_value Float64,
    density_p_value Float64,
    density_q_value Float64,
    is_anomaly UInt8,
    baseline_source Enum8('entity' = 1, 'population' = 2),
    baseline_days_available UInt16,
    sample_dids Array(String),
    sample_urls Array(String),
    on_watchlist UInt8
) ENGINE = MergeTree()
ORDER BY (run_timestamp, granularity, domain);

ALTER TABLE default.url_overdispersion_results ADD COLUMN IF NOT EXISTS rolling_volume_median Nullable(Float64) AFTER expected_density_lambda;
ALTER TABLE default.url_overdispersion_results ADD COLUMN IF NOT EXISTS rolling_volume_variance Nullable(Float64) AFTER rolling_volume_median;
ALTER TABLE default.url_overdispersion_results ADD COLUMN IF NOT EXISTS rolling_density_mean Nullable(Float64) AFTER rolling_volume_variance;
ALTER TABLE default.url_overdispersion_results ADD COLUMN IF NOT EXISTS rolling_density_variance Nullable(Float64) AFTER rolling_density_mean;
ALTER TABLE default.url_overdispersion_results ADD COLUMN IF NOT EXISTS volume_q_value Float64 AFTER volume_p_value;
ALTER TABLE default.url_overdispersion_results ADD COLUMN IF NOT EXISTS density_q_value Float64 AFTER density_p_value;
