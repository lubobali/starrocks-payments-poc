#!/usr/bin/env bash
# Load a generated data set into StarRocks with INSERT ... SELECT ... FROM FILES().
# data/ is mounted read-only in the container at /mnt/pennyperfect (compose.yaml).
# Every target is a Primary Key table, so loading the same files again does not duplicate rows.
# Usage: scripts/load.sh <data set name, e.g. sample>  [transaction file glob, default *.parquet]
set -euo pipefail
cd "$(dirname "$0")/.."
SET=${1:?usage: scripts/load.sh <data set> [txn glob]}
GLOB=${2:-*.parquet}
[[ -d "data/$SET" ]] || { echo "no data/$SET (run the generator first)" >&2; exit 1; }
SRC="file:///mnt/pennyperfect/$SET"

files() { echo "FILES('path' = '$SRC/$1', 'format' = 'parquet')"; }

# Loads run as pp_loader (INSERT on the data tables only, card 3.2); LOAD_USER=root to override.
run() { echo "loading $1"; shift; SR_USER=${LOAD_USER:-pp_loader} scripts/sr_sql.sh -D pennyperfect -e "$*"; }

run dim_processor "INSERT INTO dim_processor (processor_id, processor_name, markup_bps, share_bps, chargeback_cost_cents)
  SELECT processor_id, processor_name, markup_bps, share_bps, chargeback_cost_cents FROM $(files dim_processor.parquet)"

run dim_pricing_plan "INSERT INTO dim_pricing_plan (pricing_plan_id, plan_name, percent_bps, fixed_fee_cents, chargeback_fee_cents, valid_from)
  SELECT pricing_plan_id, plan_name, percent_bps, fixed_fee_cents, chargeback_fee_cents, valid_from FROM $(files dim_pricing_plan.parquet)"

run dim_interchange "INSERT INTO dim_interchange (card_brand, percent_bps, fixed_cents)
  SELECT card_brand, percent_bps, fixed_cents FROM $(files dim_interchange.parquet)"

run dim_agent "INSERT INTO dim_agent (agent_id, agent_name, agent_email, db_user, commission_split_bps, status)
  SELECT agent_id, agent_name, agent_email, db_user, commission_split_bps, status FROM $(files dim_agent.parquet)"

run dim_merchant "INSERT INTO dim_merchant (merchant_id, merchant_name, mcc, city, state, agent_id, processor_id,
    pricing_plan_id, signup_date, status, bank_account_token, bank_account_last4)
  SELECT merchant_id, merchant_name, mcc, city, state, agent_id, processor_id,
    pricing_plan_id, signup_date, status, bank_account_token, bank_account_last4 FROM $(files dim_merchant.parquet)"

run "fact_transactions ($GLOB)" "INSERT INTO fact_transactions (txn_id, txn_date, merchant_id, txn_ts, processor_id, agent_id,
    txn_type, currency, amount_cents, original_txn_id, card_token, card_last4, card_brand, card_bin)
  SELECT txn_id, txn_date, merchant_id, txn_ts, processor_id, agent_id,
    txn_type, currency, amount_cents, original_txn_id, card_token, card_last4, card_brand, card_bin
  FROM $(files "transactions/$GLOB")"

run processor_residuals "INSERT INTO processor_residuals (statement_month, processor_id, merchant_id, residual_cents)
  SELECT str_to_date(concat(statement_month, '-01'), '%Y-%m-%d'), processor_id, merchant_id, residual_cents
  FROM $(files processor_residuals.parquet)"
echo "done"
