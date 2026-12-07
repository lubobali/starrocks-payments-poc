-- Agent home dashboard, tile 2: this week by day, sales only (card 7.2).
SELECT txn_date, COUNT(*) AS sales, SUM(amount_cents) AS amount_cents
FROM pp_secure.sv_my_recent_transactions
WHERE txn_date >= CURRENT_DATE() - INTERVAL 6 DAY AND txn_type = 'sale'
GROUP BY txn_date
ORDER BY txn_date;
