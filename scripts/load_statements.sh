#!/usr/bin/env bash
# Replace the processor statements of one data set (card 3.3), like a processor sending a new
# statement for those months. The old lines of the set's months are deleted first: an upsert alone
# would keep a line the new statement no longer has (a MISSING_LINE would hide).
# pp_dba deletes (pp_loader has INSERT only); pp_loader inserts. Needs FILES(), so run it through
# scripts/with_files_allowed.sh (make statements does).
# Usage: scripts/load_statements.sh <data set>
set -euo pipefail
cd "$(dirname "$0")/.."
SET=${1:?usage: scripts/load_statements.sh <data set>}
F="data/$SET/processor_residuals.parquet"
[[ -f "$F" ]] || { echo "no $F" >&2; exit 1; }
months=$(uv run python -c "
import pyarrow.parquet as pq, re, sys
ms = sorted(set(pq.read_table('$F', columns=['statement_month'])['statement_month'].to_pylist()))
assert all(re.fullmatch(r'\d{4}-\d{2}', m) for m in ms), ms
print(','.join(f\"'{m}-01'\" for m in ms))")
SR_USER=pp_dba scripts/sr_sql.sh -D pennyperfect -e "DELETE FROM processor_residuals WHERE statement_month IN ($months)"
SR_USER=pp_loader scripts/sr_sql.sh -D pennyperfect -e "INSERT INTO processor_residuals (statement_month, processor_id, merchant_id, residual_cents)
  SELECT str_to_date(concat(statement_month, '-01'), '%Y-%m-%d'), processor_id, merchant_id, residual_cents
  FROM FILES('path' = 'file:///mnt/pennyperfect/$SET/processor_residuals.parquet', 'format' = 'parquet')"
n=$(scripts/sr_sql.sh -D pennyperfect -N -e "SELECT count(*) FROM processor_residuals WHERE statement_month IN ($months)")
echo "$SET: statements replaced for $(echo "$months" | tr ',' '\n' | wc -l | tr -d ' ') months, $n lines"
