CREATE VIEW `sv_my_recent_transactions` (`txn_id` COMMENT "Transaction id", `txn_date` COMMENT "Transaction date (UTC); only the last 35 days, today included", `txn_ts` COMMENT "Transaction time (UTC)", `merchant_id` COMMENT "Merchant id", `processor_id` COMMENT "Processor id", `txn_type` COMMENT "sale, refund or chargeback", `currency` COMMENT "Currency (USD)", `amount_cents` COMMENT "Amount in integer cents; negative for refunds and chargebacks", `original_txn_id` COMMENT "For a refund or chargeback: the sale it reverses", `card_brand` COMMENT "Card brand", `card_last4` COMMENT "Last 4 digits of the card (never the full number, ADR 0001)")
COMMENT "Transactions of the agent who runs the query, last 35 days only (fast for dashboards). Card: brand and last 4 only." SECURITY NONE AS SELECT * FROM (
    SELECT t.txn_id, t.txn_date, t.txn_ts, t.merchant_id, t.processor_id, t.txn_type, t.currency,
           t.amount_cents, t.original_txn_id, t.card_brand, t.card_last4
    FROM pennyperfect.fact_transactions t
    JOIN pennyperfect.dim_agent a ON a.agent_id = t.agent_id
    WHERE a.status = 'active'
      AND a.db_user = regexp_extract(current_user(), '^''([^'']+)''@', 1)
      AND t.txn_date >= CURRENT_DATE() - INTERVAL 35 DAY
    LIMIT 9.22E18
) own;;

CREATE TABLE `fact_transactions` (
  `txn_id` bigint(20) NOT NULL COMMENT "",
  `txn_date` date NOT NULL COMMENT "",
  `merchant_id` bigint(20) NOT NULL COMMENT "",
  `txn_ts` datetime NOT NULL COMMENT "",
  `processor_id` bigint(20) NOT NULL COMMENT "",
  `agent_id` bigint(20) NOT NULL COMMENT "",
  `txn_type` varchar(16) NOT NULL COMMENT "",
  `currency` char(3) NOT NULL COMMENT "",
  `amount_cents` bigint(20) NOT NULL COMMENT "",
  `original_txn_id` bigint(20) NULL COMMENT "",
  `card_token` varchar(32) NOT NULL COMMENT "",
  `card_last4` char(4) NOT NULL COMMENT "",
  `card_brand` varchar(16) NOT NULL COMMENT "",
  `card_bin` char(6) NOT NULL COMMENT ""
) ENGINE=OLAP
PRIMARY KEY(`txn_id`, `txn_date`, `merchant_id`)
PARTITION BY date_trunc('day', txn_date)
DISTRIBUTED BY HASH(`merchant_id`)
ORDER BY(`agent_id`, `merchant_id`, `txn_ts`)
PROPERTIES (
"compression" = "LZ4",
"enable_persistent_index" = "true",
"fast_schema_evolution" = "true",
"foreign_key_constraints" = "(merchant_id) REFERENCES default_catalog.pennyperfect.dim_merchant(merchant_id);(processor_id) REFERENCES default_catalog.pennyperfect.dim_processor(processor_id);(card_brand) REFERENCES default_catalog.pennyperfect.dim_interchange(card_brand)",
"partition_retention_condition" = "txn_date >= CURRENT_DATE() - INTERVAL 18 MONTH",
"replicated_storage" = "true",
"replication_num" = "1"
);;

CREATE TABLE `dim_agent` (
  `agent_id` bigint(20) NOT NULL COMMENT "",
  `agent_name` varchar(128) NOT NULL COMMENT "",
  `agent_email` varchar(256) NOT NULL COMMENT "",
  `db_user` varchar(64) NOT NULL COMMENT "",
  `commission_split_bps` bigint(20) NOT NULL COMMENT "",
  `status` varchar(16) NOT NULL COMMENT ""
) ENGINE=OLAP
PRIMARY KEY(`agent_id`)
DISTRIBUTED BY HASH(`agent_id`)
PROPERTIES (
"compression" = "LZ4",
"enable_persistent_index" = "true",
"fast_schema_evolution" = "true",
"replicated_storage" = "true",
"replication_num" = "1"
);;

CREATE MATERIALIZED VIEW `mv_residual_commission` (`month_start`, `processor_id`, `merchant_id`, `agent_id`, `txn_count`, `sales_cents`, `refunds_cents`, `chargebacks_cents`, `merchant_fee_cents`, `processor_cost_cents`, `net_cents`, `residual_cents`, `commission_cents`)
PARTITION BY (`month_start`)
DISTRIBUTED BY HASH(`merchant_id`)
REFRESH ASYNC
PROPERTIES (
"replicated_storage" = "true",
"excluded_trigger_tables" = "dim_processor,dim_agent",
"replication_num" = "1",
"excluded_refresh_tables" = "dim_processor,dim_agent",
"partition_retention_condition" = "month_start >= CURRENT_DATE() - INTERVAL 18 MONTH",
"storage_medium" = "HDD"
)
AS SELECT
    r.month_start,
    r.processor_id,
    r.merchant_id,
    r.agent_id,
    r.txn_count,
    r.sales_cents,
    r.refunds_cents,
    r.chargebacks_cents,
    r.merchant_fee_cents,
    r.processor_cost_cents,
    r.net_cents,
    r.residual_cents,

    CASE WHEN r.residual_cents * a.commission_split_bps >= 0
         THEN (r.residual_cents * a.commission_split_bps * 2 + 10000) DIV 20000
         ELSE -((-r.residual_cents * a.commission_split_bps * 2 + 10000) DIV 20000) END
        AS commission_cents
FROM (
    SELECT
        mm.*,
        mm.merchant_fee_cents - mm.processor_cost_cents AS net_cents,

        CASE WHEN (mm.merchant_fee_cents - mm.processor_cost_cents) * pr.share_bps >= 0
             THEN ((mm.merchant_fee_cents - mm.processor_cost_cents) * pr.share_bps * 2 + 10000) DIV 20000
             ELSE -((-(mm.merchant_fee_cents - mm.processor_cost_cents) * pr.share_bps * 2 + 10000) DIV 20000) END
            AS residual_cents
    FROM mv_merchant_month mm
    JOIN dim_processor pr ON pr.processor_id = mm.processor_id
) r
JOIN dim_agent a ON a.agent_id = r.agent_id;;
