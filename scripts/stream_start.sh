#!/usr/bin/env bash
# Create the topic and the Routine Load job if they do not exist (safe to re-run).
set -euo pipefail
cd "$(dirname "$0")/.."
scripts/create_topic.sh >/dev/null
if scripts/sr_sql.sh -D pennyperfect -N -e "SHOW ROUTINE LOAD FOR pp_transactions_stream" 2>/dev/null | grep -q .; then
  echo "job pp_transactions_stream already exists"
else
  scripts/sr_sql.sh < sql/06_routine_load.sql && echo "job pp_transactions_stream created"
fi
scripts/sr_sql.sh -D pennyperfect -e "SHOW ROUTINE LOAD FOR pp_transactions_stream\G" | grep -E "^ +(Name|State):"
