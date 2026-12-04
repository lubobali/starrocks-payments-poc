#!/usr/bin/env bash
# Empty the data tables before loading a different data set. Data sets reuse the same ids
# (txn_id from 1, merchant_id from 100001), and Primary Key tables would silently overwrite rows
# across sets. dim_date (calendar) is kept.
set -euo pipefail
cd "$(dirname "$0")/.."
for t in fact_transactions processor_residuals dim_merchant dim_agent dim_processor dim_pricing_plan dim_interchange; do
  scripts/sr_sql.sh -D pennyperfect -e "TRUNCATE TABLE $t"
done
echo "data tables emptied"
