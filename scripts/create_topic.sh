#!/usr/bin/env bash
# Create the live transactions topic (safe to re-run): 3 partitions, keep 7 days.
# 7 days = how long a paused Routine Load job can wait before messages expire (docs/runbook.md).
set -euo pipefail
TOPIC="${1:-pp.transactions}"
if docker exec pennyperfect-redpanda rpk topic describe "$TOPIC" >/dev/null 2>&1; then
  echo "topic $TOPIC already exists"
else
  docker exec pennyperfect-redpanda rpk topic create "$TOPIC" -p 3 -r 1 -c retention.ms=604800000
fi
docker exec pennyperfect-redpanda rpk topic describe "$TOPIC" -p | head -5
