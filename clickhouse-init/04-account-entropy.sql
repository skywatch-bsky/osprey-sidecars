CREATE TABLE IF NOT EXISTS default.account_entropy_results (
    run_timestamp DateTime64(3),
    user_id String,
    window_start DateTime64(3),
    window_end DateTime64(3),
    post_count UInt64,
    hourly_entropy Float64,
    interval_entropy Float64,
    hourly_entropy_norm Float64,
    interval_entropy_norm Float64,
    mean_interval_seconds Float64,
    stddev_interval_seconds Float64,
    interval_cv Float64,
    is_bot_like UInt8,
    hourly_flag UInt8,
    interval_flag UInt8,
    cv_flag UInt8,
    sample_rkeys Array(String)
) ENGINE = MergeTree()
ORDER BY (run_timestamp, user_id);

ALTER TABLE default.account_entropy_results ADD COLUMN IF NOT EXISTS hourly_entropy_norm Float64 AFTER interval_entropy;
ALTER TABLE default.account_entropy_results ADD COLUMN IF NOT EXISTS interval_entropy_norm Float64 AFTER hourly_entropy_norm;
ALTER TABLE default.account_entropy_results ADD COLUMN IF NOT EXISTS interval_cv Float64 AFTER stddev_interval_seconds;
ALTER TABLE default.account_entropy_results ADD COLUMN IF NOT EXISTS cv_flag UInt8 AFTER interval_flag;
