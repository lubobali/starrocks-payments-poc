-- Agent home dashboard, tile 3: commission this month and last month, from the money MV (card 7.2).
SELECT month_start, SUM(commission_cents) AS commission_cents
FROM pp_secure.sv_my_earnings
WHERE month_start >= date_trunc('month', CURRENT_DATE()) - INTERVAL 1 MONTH
GROUP BY month_start
ORDER BY month_start;
