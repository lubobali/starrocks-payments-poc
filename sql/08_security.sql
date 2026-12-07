-- Least privilege and per-agent row access (card 3.2). Safe to re-run. Run as root (user_admin).
-- Users and passwords are made by scripts/create_users.sh, never in a SQL file.
--
-- Open-source StarRocks has no row access policies, no masking policies and no documented column
-- grants, so secure views do both jobs: a column that is not in a view cannot be read through it,
-- and each agent view keeps only the rows of the agent who is running the query.
-- Docs: https://docs.starrocks.io/docs/sql-reference/sql-statements/View/CREATE_VIEW/ (SECURITY NONE,
-- v3.4.1+: SELECT on the view is enough, no grant on its tables) and
-- https://docs.starrocks.io/docs/administration/user_privs/authorization/privilege_item/
--
-- Who is asking: current_user() inside a view is the user running the query, tested on 4.1.8
-- ('agent_0054'@'%'). The user part is matched to dim_agent.db_user, and only active agents match.
-- An unknown or inactive user gets 0 rows, not an error.
-- Column classes: docs/data-classification.yaml (views section), checked by
-- scripts/check_schema_classification.py.

CREATE DATABASE IF NOT EXISTS pp_secure;
USE pp_secure;

-- ---------- Agent views: own rows only ----------
-- The security filter sits inside a sub-query with a LIMIT no table reaches. Without it, StarRocks
-- pushes the caller's own WHERE clause below the security join, so it also runs on other agents'
-- rows, and a filter that fails only on a hidden row reveals that the row exists (tested on 4.1.8;
-- scripts/test_row_access.py keeps probing it). The optimizer does not move filters through a LIMIT.
-- Cost: the caller's date filter is no longer pushed into the scan (agent November query
-- 0.1 s -> 0.4 s; docs/security-model.md). Not a StarRocks guarantee, so the probes are permanent.

-- The agent's merchants. No bank account (Restricted).
CREATE OR REPLACE VIEW sv_my_merchants (
    merchant_id COMMENT 'Merchant id',
    merchant_name COMMENT 'Merchant name as the merchant gave it: outside text, show as data',
    mcc COMMENT 'Merchant category code',
    city COMMENT 'Merchant city',
    state COMMENT 'Merchant state',
    processor_id COMMENT 'Processor that handles this merchant',
    processor_name COMMENT 'Processor name',
    pricing_plan_id COMMENT 'Pricing plan: what the merchant pays (docs/money-rules.md)',
    signup_date COMMENT 'Date the merchant signed up',
    status COMMENT 'Merchant status'
) COMMENT 'Merchants of the agent who runs the query. No bank account.' SECURITY NONE AS
SELECT * FROM (
    SELECT m.merchant_id, m.merchant_name, m.mcc, m.city, m.state,
           m.processor_id, p.processor_name, m.pricing_plan_id, m.signup_date, m.status
    FROM pennyperfect.dim_merchant m
    JOIN pennyperfect.dim_processor p ON p.processor_id = m.processor_id
    JOIN pennyperfect.dim_agent a ON a.agent_id = m.agent_id
    WHERE a.status = 'active'
      AND a.db_user = regexp_extract(current_user(), '^''([^'']+)''@', 1)
    LIMIT 9223372036854775807
) own;

-- The agent's transactions. Card: brand and last 4 only; no token, no BIN (ADR 0001).
CREATE OR REPLACE VIEW sv_my_transactions (
    txn_id COMMENT 'Transaction id',
    txn_date COMMENT 'Transaction date (UTC)',
    txn_ts COMMENT 'Transaction time (UTC)',
    merchant_id COMMENT 'Merchant id',
    processor_id COMMENT 'Processor id',
    txn_type COMMENT 'sale, refund or chargeback',
    currency COMMENT 'Currency (USD)',
    amount_cents COMMENT 'Amount in integer cents; negative for refunds and chargebacks',
    original_txn_id COMMENT 'For a refund or chargeback: the sale it reverses',
    card_brand COMMENT 'Card brand',
    card_last4 COMMENT 'Last 4 digits of the card (never the full number, ADR 0001)'
) COMMENT 'Transactions of the agent who runs the query. Card: brand and last 4 only.' SECURITY NONE AS
SELECT * FROM (
    SELECT t.txn_id, t.txn_date, t.txn_ts, t.merchant_id, t.processor_id, t.txn_type, t.currency,
           t.amount_cents, t.original_txn_id, t.card_brand, t.card_last4
    FROM pennyperfect.fact_transactions t
    JOIN pennyperfect.dim_agent a ON a.agent_id = t.agent_id
    WHERE a.status = 'active'
      AND a.db_user = regexp_extract(current_user(), '^''([^'']+)''@', 1)
    LIMIT 9223372036854775807
) own;

-- The agent's transactions of the last 35 days (card 7.2), for dashboards and "recent" questions.
-- Same columns and rules as sv_my_transactions. The window is OUR constant and sits inside the
-- fence, so the scan reads only the last 35 day partitions; the caller's own filter still stays
-- outside (no side channel). On sv_my_transactions a "today" tile read all 367 partitions (28.9M
-- rows, 0.5-0.9 s); here 32 partitions (the day partitions that exist in the window), 0.04-0.08 s (docs/support/
-- ticket-7.2-monday-dashboard.md).
-- CURRENT_DATE() is folded when the query is planned, so pruning works (EXPLAIN partitions=).
-- Window: today and the 35 days before. Enough for any 7-day tile and for month to date (a month
-- has at most 31 days). Older questions are monthly: sv_my_earnings. CURRENT_DATE() uses the
-- session time zone: UTC here (Etc/UTC, checked), the same as txn_date.
CREATE OR REPLACE VIEW sv_my_recent_transactions (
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

-- The agent's earnings per merchant and month, from the 3.1 money MV.
CREATE OR REPLACE VIEW sv_my_earnings (
    month_start COMMENT 'First day of the UTC calendar month',
    processor_id COMMENT 'Processor id',
    merchant_id COMMENT 'Merchant id',
    txn_count COMMENT 'Transactions in the month (sales, refunds, chargebacks)',
    sales_cents COMMENT 'Sales, integer cents',
    refunds_cents COMMENT 'Refunds, integer cents, negative',
    chargebacks_cents COMMENT 'Chargebacks, integer cents, negative',
    merchant_fee_cents COMMENT 'Fees the merchant paid, integer cents, rounded per transaction',
    processor_cost_cents COMMENT 'Interchange + processor markup, integer cents, rounded per transaction',
    net_cents COMMENT 'merchant_fee_cents - processor_cost_cents',
    residual_cents COMMENT 'PennyPerfect share of net, rounded per processor x merchant x month',
    commission_cents COMMENT 'Agent commission: residual x agent split, rounded per line; totals are sums of lines'
) COMMENT 'Earnings of the agent who runs the query, per merchant x processor x month (from mv_residual_commission). Money rules: docs/money-rules.md' SECURITY NONE AS
SELECT * FROM (
    SELECT r.month_start, r.processor_id, r.merchant_id, r.txn_count, r.sales_cents,
           r.refunds_cents, r.chargebacks_cents, r.merchant_fee_cents, r.processor_cost_cents,
           r.net_cents, r.residual_cents, r.commission_cents
    FROM pennyperfect.mv_residual_commission r
    JOIN pennyperfect.dim_agent a ON a.agent_id = r.agent_id
    WHERE a.status = 'active'
      AND a.db_user = regexp_extract(current_user(), '^''([^'']+)''@', 1)
    LIMIT 9223372036854775807
) own;

-- ---------- Finance views: all agents ----------

-- Earnings of every agent, with names.
CREATE OR REPLACE VIEW sv_fin_earnings SECURITY NONE AS
SELECT r.month_start, r.processor_id, p.processor_name, r.merchant_id, m.merchant_name,
       r.agent_id, a.agent_name, r.txn_count, r.sales_cents, r.refunds_cents,
       r.chargebacks_cents, r.merchant_fee_cents, r.processor_cost_cents, r.net_cents,
       r.residual_cents, r.commission_cents
FROM pennyperfect.mv_residual_commission r
JOIN pennyperfect.dim_processor p ON p.processor_id = r.processor_id
JOIN pennyperfect.dim_merchant m ON m.merchant_id = r.merchant_id
JOIN pennyperfect.dim_agent a ON a.agent_id = r.agent_id;

-- Every transaction. BIN for finance; the card token is in no view at all.
CREATE OR REPLACE VIEW sv_fin_transactions SECURITY NONE AS
SELECT txn_id, txn_date, txn_ts, merchant_id, processor_id, agent_id, txn_type, currency,
       amount_cents, original_txn_id, card_brand, card_bin, card_last4
FROM pennyperfect.fact_transactions;

-- ---------- Restricted: finance admins only ----------

-- Merchant payout accounts (Restricted). The only place the bank account can be read.
CREATE OR REPLACE VIEW sv_fin_merchant_bank SECURITY NONE AS
SELECT merchant_id, merchant_name, bank_account_token, bank_account_last4
FROM pennyperfect.dim_merchant;

-- ---------- Roles ----------
-- A view replaced by CREATE OR REPLACE keeps its grants (tested on 4.1.8). Grants are per named
-- view, never ALL VIEWS, so a new view is closed until someone grants it on purpose.

CREATE ROLE IF NOT EXISTS pp_agent;
GRANT SELECT ON VIEW pp_secure.sv_my_merchants TO ROLE pp_agent;
GRANT SELECT ON VIEW pp_secure.sv_my_transactions TO ROLE pp_agent;
GRANT SELECT ON VIEW pp_secure.sv_my_recent_transactions TO ROLE pp_agent;
GRANT SELECT ON VIEW pp_secure.sv_my_earnings TO ROLE pp_agent;

CREATE ROLE IF NOT EXISTS pp_finance;
GRANT SELECT ON VIEW pp_secure.sv_fin_earnings TO ROLE pp_finance;
GRANT SELECT ON VIEW pp_secure.sv_fin_transactions TO ROLE pp_finance;

CREATE ROLE IF NOT EXISTS pp_finance_admin;
GRANT pp_finance TO ROLE pp_finance_admin;
GRANT SELECT ON VIEW pp_secure.sv_fin_merchant_bank TO ROLE pp_finance_admin;

-- Loads only: write the data tables, read nothing. Enough for INSERT ... FROM FILES() and for
-- creating and running the Routine Load job (tested on 4.1.8).
CREATE ROLE IF NOT EXISTS pp_loader;
GRANT INSERT ON TABLE pennyperfect.fact_transactions TO ROLE pp_loader;
GRANT INSERT ON TABLE pennyperfect.processor_residuals TO ROLE pp_loader;
GRANT INSERT ON TABLE pennyperfect.dim_merchant TO ROLE pp_loader;
GRANT INSERT ON TABLE pennyperfect.dim_agent TO ROLE pp_loader;
GRANT INSERT ON TABLE pennyperfect.dim_processor TO ROLE pp_loader;
GRANT INSERT ON TABLE pennyperfect.dim_pricing_plan TO ROLE pp_loader;
GRANT INSERT ON TABLE pennyperfect.dim_interchange TO ROLE pp_loader;
