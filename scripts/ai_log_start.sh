#!/usr/bin/env bash
# Create the AI call-log topics and their Routine Load jobs if they do not exist (safe to re-run).
# Card 4.2. The jobs run as pp_loader (INSERT on the pp_ai tables only), never root.
# Run make schema (sql/13_ai_log.sql) and make security first. One job per SQL file, so a
# missing job is created even when the other one exists.
set -euo pipefail
cd "$(dirname "$0")/.."
for topic in pp.ai_tool_calls pp.ai_answers; do
  scripts/create_topic.sh "$topic" >/dev/null
done
for pair in pp_ai_tool_calls_stream:sql/14_ai_tool_calls_routine_load.sql \
            pp_ai_answers_stream:sql/15_ai_answers_routine_load.sql; do
  job="${pair%%:*}" file="${pair#*:}"
  if scripts/sr_sql.sh -D pp_ai -N -e "SHOW ROUTINE LOAD FOR $job" 2>/dev/null | grep -q .; then
    echo "job $job already exists"
  else
    SR_USER=pp_loader scripts/sr_sql.sh -D pp_ai < "$file"
    echo "job $job created (runs as pp_loader)"
  fi
done
scripts/sr_sql.sh -D pp_ai -e "SHOW ROUTINE LOAD\G" | grep -E "^ +(Name|State):"
