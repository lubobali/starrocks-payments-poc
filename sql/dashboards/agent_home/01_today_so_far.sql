-- Agent home dashboard, tile 1: today so far (card 7.2). Runs as the agent's read-only user.
SELECT COUNT(*) AS transactions, SUM(amount_cents) AS amount_cents
FROM pp_secure.sv_my_recent_transactions
WHERE txn_date = CURRENT_DATE();
