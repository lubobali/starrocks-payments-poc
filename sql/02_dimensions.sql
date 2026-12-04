-- Dimension tables: small Primary Key tables, one row per key. Safe to re-run.
-- Column classes are in docs/data-classification.yaml (checked by scripts/check_schema_classification.py).
USE pennyperfect;

CREATE TABLE IF NOT EXISTS dim_processor (
    processor_id          BIGINT       NOT NULL,
    processor_name        VARCHAR(64)  NOT NULL,
    markup_bps            BIGINT       NOT NULL,
    share_bps             BIGINT       NOT NULL,
    chargeback_cost_cents BIGINT       NOT NULL
) PRIMARY KEY (processor_id)
DISTRIBUTED BY HASH (processor_id);

CREATE TABLE IF NOT EXISTS dim_pricing_plan (
    pricing_plan_id      BIGINT      NOT NULL,
    plan_name            VARCHAR(64) NOT NULL,
    percent_bps          BIGINT      NOT NULL,
    fixed_fee_cents      BIGINT      NOT NULL,
    chargeback_fee_cents BIGINT      NOT NULL,
    valid_from           DATE        NOT NULL
) PRIMARY KEY (pricing_plan_id)
DISTRIBUTED BY HASH (pricing_plan_id);

CREATE TABLE IF NOT EXISTS dim_interchange (
    card_brand  VARCHAR(16) NOT NULL,
    percent_bps BIGINT      NOT NULL,
    fixed_cents BIGINT      NOT NULL
) PRIMARY KEY (card_brand)
DISTRIBUTED BY HASH (card_brand);

CREATE TABLE IF NOT EXISTS dim_agent (
    agent_id             BIGINT       NOT NULL,
    agent_name           VARCHAR(128) NOT NULL,
    agent_email          VARCHAR(256) NOT NULL,
    db_user              VARCHAR(64)  NOT NULL,
    commission_split_bps BIGINT       NOT NULL,
    status               VARCHAR(16)  NOT NULL
) PRIMARY KEY (agent_id)
DISTRIBUTED BY HASH (agent_id);

CREATE TABLE IF NOT EXISTS dim_merchant (
    merchant_id        BIGINT       NOT NULL,
    merchant_name      VARCHAR(128) NOT NULL,
    mcc                CHAR(4)      NOT NULL,
    city               VARCHAR(64)  NOT NULL,
    state              CHAR(2)      NOT NULL,
    agent_id           BIGINT       NOT NULL,
    processor_id       BIGINT       NOT NULL,
    pricing_plan_id    BIGINT       NOT NULL,
    signup_date        DATE         NOT NULL,
    status             VARCHAR(16)  NOT NULL,
    bank_account_token VARCHAR(32)  NOT NULL,   -- restricted
    bank_account_last4 CHAR(4)      NOT NULL    -- restricted
) PRIMARY KEY (merchant_id)
DISTRIBUTED BY HASH (merchant_id);
