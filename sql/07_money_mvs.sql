-- Residuals and commissions as async materialized views (card 3.1).
USE pennyperfect;
-- Rules: docs/money-rules.md. Design and evidence: docs/reports.md.
-- Run inside the target database (scripts/apply_sql.sh uses pennyperfect; the E1-E8 test uses its own).
--
-- div_round(n, d), half away from zero, integers only (tested against generator.money, 981 cases):
--   CASE WHEN n >= 0 THEN (n * 2 + d) DIV (d * 2) ELSE -((-n * 2 + d) DIV (d * 2)) END
-- BIGINT overflow wraps silently on 4.1.8; the bounds that keep us far from it are in money-rules.md.

-- Declared (not enforced) keys. Without them StarRocks will not answer a query on fact_transactions
-- alone from layer 1, because the MV's inner joins could have dropped rows ("no FK constraints" in
-- TRACE REASON MV). They are true by construction; scripts/verify_money.py proves no row is dropped.
ALTER TABLE dim_merchant SET ("unique_constraints" = "merchant_id");
ALTER TABLE dim_processor SET ("unique_constraints" = "processor_id");
ALTER TABLE dim_interchange SET ("unique_constraints" = "card_brand");
ALTER TABLE dim_pricing_plan SET ("unique_constraints" = "pricing_plan_id");
ALTER TABLE dim_merchant SET ("foreign_key_constraints" = "(pricing_plan_id) REFERENCES dim_pricing_plan(pricing_plan_id)");
ALTER TABLE fact_transactions SET ("foreign_key_constraints" = "(merchant_id) REFERENCES dim_merchant(merchant_id);(processor_id) REFERENCES dim_processor(processor_id);(card_brand) REFERENCES dim_interchange(card_brand)");

-- Layer 1: fee and cost of every transaction, summed per month x processor x merchant x agent.
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_merchant_month
PARTITION BY month_start
DISTRIBUTED BY HASH (merchant_id)
-- Every 15 minutes, and only months whose day partitions changed. In practice the current month:
-- refunds and chargebacks count in the month they happen, so closed months do not change.
REFRESH ASYNC EVERY (INTERVAL 15 MINUTE)
PROPERTIES (
    -- A change to a rate or merchant table must not silently re-price closed months.
    -- Corrections are explicit: REFRESH MATERIALIZED VIEW ... PARTITION START (...) END (...) FORCE.
    "excluded_trigger_tables" = "dim_merchant,dim_pricing_plan,dim_interchange,dim_processor",
    "excluded_refresh_tables" = "dim_merchant,dim_pricing_plan,dim_interchange,dim_processor",
    "partition_retention_condition" = "month_start >= CURRENT_DATE() - INTERVAL 18 MONTH"
)
AS
SELECT
    date_trunc('month', f.txn_date) AS month_start,
    f.processor_id,
    f.merchant_id,
    f.agent_id,
    count(*) AS txn_count,
    sum(f.amount_cents) AS amount_cents,
    sum(if(f.txn_type = 'sale', f.amount_cents, 0)) AS sales_cents,
    sum(if(f.txn_type = 'refund', f.amount_cents, 0)) AS refunds_cents,
    sum(if(f.txn_type = 'chargeback', f.amount_cents, 0)) AS chargebacks_cents,
    -- merchant fee = div_round(amount x plan %) + fixed fee (sale) or chargeback fee
    sum(
        CASE WHEN f.amount_cents * pp.percent_bps >= 0
             THEN (f.amount_cents * pp.percent_bps * 2 + 10000) DIV 20000
             ELSE -((-f.amount_cents * pp.percent_bps * 2 + 10000) DIV 20000) END
        + CASE f.txn_type WHEN 'sale' THEN pp.fixed_fee_cents
                          WHEN 'chargeback' THEN pp.chargeback_fee_cents ELSE 0 END
    ) AS merchant_fee_cents,
    -- processor cost = div_round(amount x (interchange % + markup)) + interchange fixed (sale)
    --                  or chargeback cost
    sum(
        CASE WHEN f.amount_cents * (ic.percent_bps + pr.markup_bps) >= 0
             THEN (f.amount_cents * (ic.percent_bps + pr.markup_bps) * 2 + 10000) DIV 20000
             ELSE -((-f.amount_cents * (ic.percent_bps + pr.markup_bps) * 2 + 10000) DIV 20000) END
        + CASE f.txn_type WHEN 'sale' THEN ic.fixed_cents
                          WHEN 'chargeback' THEN pr.chargeback_cost_cents ELSE 0 END
    ) AS processor_cost_cents
FROM fact_transactions f
JOIN dim_merchant m ON m.merchant_id = f.merchant_id
JOIN dim_pricing_plan pp ON pp.pricing_plan_id = m.pricing_plan_id
JOIN dim_interchange ic ON ic.card_brand = f.card_brand
JOIN dim_processor pr ON pr.processor_id = f.processor_id
GROUP BY date_trunc('month', f.txn_date), f.processor_id, f.merchant_id, f.agent_id;

-- Layer 2 (on layer 1): residual per processor x merchant x month, commission per agent line.
-- Refreshes when layer 1 changes. The report reads this.
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_residual_commission
PARTITION BY month_start
DISTRIBUTED BY HASH (merchant_id)
REFRESH ASYNC
PROPERTIES (
    "excluded_trigger_tables" = "dim_processor,dim_agent",
    "excluded_refresh_tables" = "dim_processor,dim_agent",
    "partition_retention_condition" = "month_start >= CURRENT_DATE() - INTERVAL 18 MONTH"
)
AS
SELECT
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
    -- commission = div_round(residual x agent split)
    CASE WHEN r.residual_cents * a.commission_split_bps >= 0
         THEN (r.residual_cents * a.commission_split_bps * 2 + 10000) DIV 20000
         ELSE -((-r.residual_cents * a.commission_split_bps * 2 + 10000) DIV 20000) END
        AS commission_cents
FROM (
    SELECT
        mm.*,
        mm.merchant_fee_cents - mm.processor_cost_cents AS net_cents,
        -- residual = div_round(net x PennyPerfect's share)
        CASE WHEN (mm.merchant_fee_cents - mm.processor_cost_cents) * pr.share_bps >= 0
             THEN ((mm.merchant_fee_cents - mm.processor_cost_cents) * pr.share_bps * 2 + 10000) DIV 20000
             ELSE -((-(mm.merchant_fee_cents - mm.processor_cost_cents) * pr.share_bps * 2 + 10000) DIV 20000) END
            AS residual_cents
    FROM mv_merchant_month mm
    JOIN dim_processor pr ON pr.processor_id = mm.processor_id
) r
JOIN dim_agent a ON a.agent_id = r.agent_id;
