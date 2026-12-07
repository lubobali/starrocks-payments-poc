-- Agent home dashboard, tile 4: refunds and chargebacks in the last 7 days (card 7.2).
SELECT txn_type, COUNT(*) AS transactions, SUM(amount_cents) AS amount_cents
FROM pp_secure.sv_my_recent_transactions
WHERE txn_date >= CURRENT_DATE() - INTERVAL 6 DAY AND txn_type IN ('refund', 'chargeback')
GROUP BY txn_type;
