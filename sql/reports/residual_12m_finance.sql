-- The 12-month residual report as finance runs it: through the secured path (finance's view, as
-- the finance user), success criterion 1 as defined in docs/onboarding/handoff.md (card 8.2).
--   SR_USER=finance_demo scripts/sr_sql.sh < sql/reports/residual_12m_finance.sql
SELECT date_format(month_start, '%Y-%m') AS month,
       processor_name,
       count(DISTINCT merchant_id) AS merchants,
       sum(txn_count) AS transactions,
       sum(net_cents) AS net_cents,
       sum(residual_cents) AS residual_cents,
       sum(commission_cents) AS commission_cents
FROM pp_secure.sv_fin_earnings
WHERE month_start >= '2025-12-01' AND month_start < '2026-12-01'
GROUP BY 1, 2
ORDER BY 1, 2;
