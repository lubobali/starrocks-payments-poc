-- The same 12-month residual report straight from fact_transactions, for comparison.
-- Run with SET enable_materialized_view_rewrite = false, or StarRocks may answer it from the MV.
USE pennyperfect;
WITH mm AS (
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
WHERE f.txn_date >= '2025-12-01' AND f.txn_date < '2026-12-01'
GROUP BY date_trunc('month', f.txn_date), f.processor_id, f.merchant_id, f.agent_id
),
r AS (
    SELECT mm.*, mm.merchant_fee_cents - mm.processor_cost_cents AS net_cents,
        CASE WHEN (mm.merchant_fee_cents - mm.processor_cost_cents) * pr.share_bps >= 0
             THEN ((mm.merchant_fee_cents - mm.processor_cost_cents) * pr.share_bps * 2 + 10000) DIV 20000
             ELSE -((-(mm.merchant_fee_cents - mm.processor_cost_cents) * pr.share_bps * 2 + 10000) DIV 20000) END
            AS residual_cents
    FROM mm JOIN dim_processor pr ON pr.processor_id = mm.processor_id
),
c AS (
    SELECT r.*,
        CASE WHEN r.residual_cents * a.commission_split_bps >= 0
             THEN (r.residual_cents * a.commission_split_bps * 2 + 10000) DIV 20000
             ELSE -((-r.residual_cents * a.commission_split_bps * 2 + 10000) DIV 20000) END
            AS commission_cents
    FROM r JOIN dim_agent a ON a.agent_id = r.agent_id
)
SELECT date_format(c.month_start, '%Y-%m') AS month, p.processor_name,
       count(DISTINCT c.merchant_id) AS merchants, sum(c.txn_count) AS transactions,
       sum(c.net_cents) AS net_cents, sum(c.residual_cents) AS residual_cents,
       sum(c.commission_cents) AS commission_cents
FROM c JOIN dim_processor p ON p.processor_id = c.processor_id
GROUP BY 1, 2
ORDER BY 1, 2;
