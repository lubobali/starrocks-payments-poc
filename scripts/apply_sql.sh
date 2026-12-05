#!/usr/bin/env bash
# Apply every sql/NN_*.sql file in order. Each file is safe to re-run (IF NOT EXISTS), except the Routine Load job.
set -euo pipefail
cd "$(dirname "$0")/.."
for f in sql/[0-9][0-9]_*.sql; do
  if [[ "$f" == *routine_load* ]]; then echo "skipping $f (make stream-start creates the job)"; continue; fi
  echo "applying $f"
  scripts/sr_sql.sh < "$f"
done
