-- Repro for the product feedback (card 8.1): an async materialized view is behind its base
-- table, and nothing in information_schema says so. StarRocks 4.1.8, shared-nothing.
-- Runs only in the scratch database pp_feedback_repro, which the last step drops.
-- scripts/repro_mv_staleness.py runs each "-- step:" block in order (make feedback-repro).

-- step: setup
DROP DATABASE IF EXISTS pp_feedback_repro FORCE;
CREATE DATABASE pp_feedback_repro;
CREATE TABLE pp_feedback_repro.sales (
  sale_date DATE NOT NULL,
  merchant_id INT NOT NULL,
  amount_cents BIGINT NOT NULL
)
DUPLICATE KEY (sale_date, merchant_id)
PARTITION BY date_trunc('month', sale_date)
DISTRIBUTED BY HASH (merchant_id) BUCKETS 1
PROPERTIES ("replication_num" = "1");
INSERT INTO pp_feedback_repro.sales VALUES
  ('2026-11-03', 1, 1000), ('2026-11-20', 2, 2500), ('2026-12-01', 1, 700);
-- Refreshes once an hour, a common setting for a finance summary.
CREATE MATERIALIZED VIEW pp_feedback_repro.sales_by_month
PARTITION BY month_start
DISTRIBUTED BY HASH (month_start) BUCKETS 1
REFRESH ASYNC EVERY (INTERVAL 1 HOUR)
PROPERTIES ("replication_num" = "1")
AS SELECT date_trunc('month', sale_date) AS month_start, count(*) AS sales, sum(amount_cents) AS amount_cents
FROM pp_feedback_repro.sales GROUP BY 1;
REFRESH MATERIALIZED VIEW pp_feedback_repro.sales_by_month WITH SYNC MODE;

-- step: new_rows
-- Two new December sales arrive after the refresh.
INSERT INTO pp_feedback_repro.sales VALUES ('2026-12-07', 2, 300), ('2026-12-07', 3, 450);

-- step: counts
SELECT
  (SELECT count(*) FROM pp_feedback_repro.sales WHERE sale_date >= '2026-12-01') AS table_dec_sales,
  (SELECT sales FROM pp_feedback_repro.sales_by_month WHERE month_start = '2026-12-01') AS mv_dec_sales;

-- step: metadata
SELECT IS_ACTIVE, LAST_REFRESH_STATE, QUERY_REWRITE_STATUS, LAST_FRESHNESS_CONFIRMED_AT
FROM information_schema.materialized_views
WHERE TABLE_SCHEMA = 'pp_feedback_repro' AND TABLE_NAME = 'sales_by_month';

-- step: debug_function
SELECT inspect_mv_refresh_info('pp_feedback_repro.sales_by_month');

-- step: columns
SELECT COLUMN_NAME FROM information_schema.columns
WHERE TABLE_SCHEMA = 'information_schema' AND TABLE_NAME = 'materialized_views';

-- step: cleanup
DROP DATABASE IF EXISTS pp_feedback_repro FORCE;
