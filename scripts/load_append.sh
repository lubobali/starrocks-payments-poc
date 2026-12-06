#!/usr/bin/env bash
# Add a data set next to what is already loaded (an older history set), one day file at a time.
# Nothing is emptied. Dimensions must be identical (same seed and --dims-start); the PK tables make
# a second load of the same files harmless. Stops if the StarRocks container passes 90% memory.
# Usage: scripts/load_append.sh <data set name>
set -euo pipefail
cd "$(dirname "$0")/.."
SET=${1:?usage: scripts/load_append.sh <data set>}
FILES=($(ls "data/$SET/transactions" | sort))
scripts/load.sh "$SET" "${FILES[0]}" >/dev/null   # dimensions, first day, processor statements
echo "${FILES[0]} (with dimensions and statements)"
for f in "${FILES[@]:1}"; do
  s=$(date +%s)
  SR_USER=${LOAD_USER:-pp_loader} scripts/sr_sql.sh -D pennyperfect -e "INSERT INTO fact_transactions (txn_id, txn_date, merchant_id, txn_ts, processor_id, agent_id, txn_type, currency, amount_cents, original_txn_id, card_token, card_last4, card_brand, card_bin) SELECT txn_id, txn_date, merchant_id, txn_ts, processor_id, agent_id, txn_type, currency, amount_cents, original_txn_id, card_token, card_last4, card_brand, card_bin FROM FILES('path'='file:///mnt/pennyperfect/$SET/transactions/$f','format'='parquet')"
  mem=$(docker stats --no-stream --format '{{.MemPerc}}' pennyperfect-sr | tr -d '%')
  echo "$f $(( $(date +%s) - s ))s mem=${mem}%"
  if awk "BEGIN{exit !($mem > 90)}"; then echo "STOP: StarRocks memory above 90% after $f"; exit 2; fi
done
echo "ALL DAYS LOADED"
