-- Fix for ticket 7.2, "agent dashboard slow on Monday morning" (PennyPerfect, StarRocks 4.1.8).
-- Run as a user with CREATE VIEW and GRANT on pp_secure (your DBA). Safe to run twice.
-- What it does: adds a view of each agent's own transactions for today and the 35 days before. The
-- window sits inside the security sub-query, so StarRocks reads only those day partitions; the
-- agent-only rule is the same as in sv_my_transactions. Nothing is deleted or changed.

CREATE OR REPLACE VIEW pp_secure.sv_my_recent_transactions (
    txn_id COMMENT 'Transaction id',
    txn_date COMMENT 'Transaction date (UTC); only today and the 35 days before',
    txn_ts COMMENT 'Transaction time (UTC)',
    merchant_id COMMENT 'Merchant id',
    processor_id COMMENT 'Processor id',
    txn_type COMMENT 'sale, refund or chargeback',
    currency COMMENT 'Currency (USD)',
    amount_cents COMMENT 'Amount in integer cents; negative for refunds and chargebacks',
    original_txn_id COMMENT 'For a refund or chargeback: the sale it reverses',
    card_brand COMMENT 'Card brand',
    card_last4 COMMENT 'Last 4 digits of the card (never the full number, ADR 0001)'
) COMMENT 'Transactions of the agent who runs the query, today and the 35 days before (fast for dashboards). Card: brand and last 4 only.' SECURITY NONE AS
SELECT * FROM (
    SELECT t.txn_id, t.txn_date, t.txn_ts, t.merchant_id, t.processor_id, t.txn_type, t.currency,
           t.amount_cents, t.original_txn_id, t.card_brand, t.card_last4
    FROM pennyperfect.fact_transactions t
    JOIN pennyperfect.dim_agent a ON a.agent_id = t.agent_id
    WHERE a.status = 'active'
      AND a.db_user = regexp_extract(current_user(), '^''([^'']+)''@', 1)
      AND t.txn_date >= CURRENT_DATE() - INTERVAL 35 DAY
    LIMIT 9223372036854775807
) own;

GRANT SELECT ON VIEW pp_secure.sv_my_recent_transactions TO ROLE pp_agent;

-- Then, in the dashboard tool: point the tiles that read raw transactions for recent days
-- ("today so far", "this week by day", "refunds and chargebacks, 7 days") at
-- pp_secure.sv_my_recent_transactions instead of pp_secure.sv_my_transactions. No other change.
-- Tiles about whole months keep reading pp_secure.sv_my_earnings.

-- ---------- Verify (as any agent user, for example agent_0054) ----------
-- 1. Pruning: expect partitions=<about 35>/<total>, not <total>/<total>.
--    EXPLAIN SELECT COUNT(*) FROM pp_secure.sv_my_recent_transactions WHERE txn_date = CURRENT_DATE();
-- 2. Profile: expect RawRowsRead about one month of that agent's rows, not all history.
--    SET enable_profile = true;
--    SELECT COUNT(*), SUM(amount_cents) FROM pp_secure.sv_my_recent_transactions WHERE txn_date = CURRENT_DATE();
--    SELECT get_query_profile(last_query_id());
-- 3. Same rows as before for the window (run both, compare):
--    SELECT COUNT(*), SUM(amount_cents) FROM pp_secure.sv_my_transactions
--      WHERE txn_date >= CURRENT_DATE() - INTERVAL 35 DAY AND txn_date < CURRENT_DATE();
--    SELECT COUNT(*), SUM(amount_cents) FROM pp_secure.sv_my_recent_transactions
--      WHERE txn_date < CURRENT_DATE();
-- 4. Agent-only rule: as one agent, a merchant id of another agent returns 0 rows:
--    SELECT COUNT(*) FROM pp_secure.sv_my_recent_transactions WHERE merchant_id = <another agent's merchant>;
