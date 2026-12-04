-- One row per card transaction. Amounts only: fees are calculated from the rate tables
-- (docs/money-rules.md). Design and reasons: docs/table-design.md.
USE pennyperfect;

CREATE TABLE IF NOT EXISTS fact_transactions (
    -- Primary key first; it must include the partition column (txn_date) and the bucket
    -- column (merchant_id). A Primary Key table makes every reload and stream replay idempotent.
    txn_id          BIGINT      NOT NULL,
    txn_date        DATE        NOT NULL,   -- UTC date of txn_ts
    merchant_id     BIGINT      NOT NULL,
    txn_ts          DATETIME    NOT NULL,   -- UTC wall clock
    processor_id    BIGINT      NOT NULL,
    agent_id        BIGINT      NOT NULL,
    txn_type        VARCHAR(16) NOT NULL,   -- sale, refund, chargeback
    currency        CHAR(3)     NOT NULL,
    amount_cents    BIGINT      NOT NULL,   -- negative for refunds and chargebacks
    original_txn_id BIGINT      NULL,       -- the sale a refund or chargeback belongs to
    card_token      VARCHAR(32) NOT NULL,   -- random token, never a hash of a card number
    card_last4      CHAR(4)     NOT NULL,
    card_brand      VARCHAR(16) NOT NULL,
    card_bin        CHAR(6)     NOT NULL
) PRIMARY KEY (txn_id, txn_date, merchant_id)
PARTITION BY date_trunc('day', txn_date)
DISTRIBUTED BY HASH (merchant_id)
ORDER BY (agent_id, merchant_id, txn_ts)
PROPERTIES (
    -- 18 months of history (docs/data-classification.md); older day partitions are dropped.
    "partition_retention_condition" = "txn_date >= CURRENT_DATE() - INTERVAL 18 MONTH"
);
