#!/usr/bin/env bash
# Wait until the StarRocks FE answers SQL and the BE reports Alive = true.
# The official quick start has no wait step; a fixed sleep is either too short or too long.
set -euo pipefail
cd "$(dirname "$0")/.."
TIMEOUT=${1:-180}
show() {  # SHOW <FRONTENDS|BACKENDS> with the .env password; on a fresh cluster (root has no
           # password yet, e.g. after a rebuild) fall back to the empty password so we can still
           # report health, and remind the user to run make lockdown.
  scripts/sr_sql.sh -B -e "SHOW $1" 2>/dev/null && return
  docker exec -e MYSQL_PWD= pennyperfect-sr mysql -h 127.0.0.1 -P 9030 -u root -B -e "SHOW $1" \
    2>/dev/null
}
alive() {  # print the Alive column
  show "$1" | awk -F'\t' 'NR==1{for(i=1;i<=NF;i++) if($i=="Alive") c=i; next} c{print $c}'
}
for ((t = 0; t < TIMEOUT; t += 3)); do
  if [[ "$(alive FRONTENDS)" == *true* && "$(alive BACKENDS)" == *true* ]]; then
    echo "StarRocks healthy: FE and BE alive (${t}s)"
    if docker exec -e MYSQL_PWD= pennyperfect-sr mysql -h 127.0.0.1 -P 9030 -u root \
        -e "SELECT 1" >/dev/null 2>&1; then
      echo "WARNING: root accepts an empty password (fresh cluster). Run: make lockdown" >&2
    fi
    exit 0
  fi
  sleep 3
done
echo "StarRocks not healthy after ${TIMEOUT}s. Check: docker logs pennyperfect-sr" >&2; exit 1
