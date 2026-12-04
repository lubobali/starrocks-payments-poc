-- What each processor says it paid PennyPerfect, per merchant and month (their statements).
USE pennyperfect;

CREATE TABLE IF NOT EXISTS processor_residuals (
    statement_month DATE   NOT NULL,   -- first day of the UTC month
    processor_id    BIGINT NOT NULL,
    merchant_id     BIGINT NOT NULL,
    residual_cents  BIGINT NOT NULL
) PRIMARY KEY (statement_month, processor_id, merchant_id)
PARTITION BY date_trunc('month', statement_month)
DISTRIBUTED BY HASH (merchant_id)
PROPERTIES (
    "partition_retention_condition" = "statement_month >= CURRENT_DATE() - INTERVAL 18 MONTH"
);
