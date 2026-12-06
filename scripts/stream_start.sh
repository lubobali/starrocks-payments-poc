#!/usr/bin/env bash
# Create the topic and the Routine Load job if they do not exist (safe to re-run).
# The job runs as pp_loader (INSERT on the data tables only), never root (card 3.2): run
# `make security` first. Generation 1 is recorded in ops_stream_jobs for scripts/stream_check.py.
set -euo pipefail
cd "$(dirname "$0")/.."
scripts/create_topic.sh >/dev/null
if scripts/sr_sql.sh -D pennyperfect -N -e "SHOW ROUTINE LOAD FOR pp_transactions_stream" 2>/dev/null | grep -q .; then
  echo "job pp_transactions_stream already exists"
else
  SR_USER=pp_loader scripts/sr_sql.sh -D pennyperfect < sql/06_routine_load.sql
  start=$(docker exec pennyperfect-redpanda rpk topic describe pp.transactions -p |
          awk 'NR>1 && NF {printf "%s\"%s\": %s", (n++ ? ", " : ""), $1, $5} END {print ""}')
  scripts/sr_sql.sh -D pennyperfect -e "INSERT INTO ops_stream_jobs VALUES (
    1 + (SELECT coalesce(max(generation), 0) FROM ops_stream_jobs), 'pp_transactions_stream',
    'pp_loader', 'pp.transactions', '{${start}}', NULL, NULL, NULL, NULL, 0, now(), NULL,
    'created by scripts/stream_start.sh')"
  echo "job pp_transactions_stream created (runs as pp_loader)"
fi
scripts/sr_sql.sh -D pennyperfect -e "SHOW ROUTINE LOAD FOR pp_transactions_stream\G" | grep -E "^ +(Name|State):"
