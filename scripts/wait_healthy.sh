#!/usr/bin/env bash
# Wait until the StarRocks FE answers SQL and the BE reports Alive = true.
# The official quick start has no wait step; a fixed sleep is either too short or too long.
set -euo pipefail
cd "$(dirname "$0")/.."
TIMEOUT=${1:-180}
alive() {  # print the Alive column of SHOW <FRONTENDS|BACKENDS>
  scripts/sr_sql.sh -B -e "SHOW $1" 2>/dev/null |
    awk -F'\t' 'NR==1{for(i=1;i<=NF;i++) if($i=="Alive") c=i; next} c{print $c}'
}
for ((t = 0; t < TIMEOUT; t += 3)); do
  if [[ "$(alive FRONTENDS)" == *true* && "$(alive BACKENDS)" == *true* ]]; then
    echo "StarRocks healthy: FE and BE alive (${t}s)"; exit 0
  fi
  sleep 3
done
echo "StarRocks not healthy after ${TIMEOUT}s. Check: docker logs pennyperfect-sr" >&2; exit 1
