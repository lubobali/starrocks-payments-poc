-- 12-month commission by agent: what PennyPerfect owes each sales agent. Reads the MV.
SELECT a.agent_id, a.agent_name,
       count(DISTINCT r.merchant_id) AS merchants,
       sum(r.residual_cents) AS residual_cents,
       sum(r.commission_cents) AS commission_cents
FROM pennyperfect.mv_residual_commission r
JOIN pennyperfect.dim_agent a ON a.agent_id = r.agent_id
WHERE r.month_start >= '2025-12-01' AND r.month_start < '2026-12-01'
GROUP BY 1, 2
ORDER BY commission_cents DESC;
