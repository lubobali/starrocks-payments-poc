-- 12-month residual report by month and processor (success criterion 1). Reads the MV.
SELECT date_format(r.month_start, '%Y-%m') AS month,
       p.processor_name,
       count(DISTINCT r.merchant_id) AS merchants,
       sum(r.txn_count) AS transactions,
       sum(r.net_cents) AS net_cents,
       sum(r.residual_cents) AS residual_cents,
       sum(r.commission_cents) AS commission_cents
FROM pennyperfect.mv_residual_commission r
JOIN pennyperfect.dim_processor p ON p.processor_id = r.processor_id
WHERE r.month_start >= '2025-12-01' AND r.month_start < '2026-12-01'
GROUP BY 1, 2
ORDER BY 1, 2;
