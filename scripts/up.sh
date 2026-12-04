#!/usr/bin/env bash
# Start StarRocks. Handles the two cases of the all-in-one image's start-up helper, which logs in
# to the FE as root (MYSQL_PWD) to register the BE:
#   - brand-new cluster (no metadata volume yet): root has no password, so start without one,
#     then run the lockdown and restart with the .env password.
#   - existing cluster: start with the .env password (compose reads it from .env).
set -euo pipefail
cd "$(dirname "$0")/.."
if ! docker volume inspect pennyperfect_fe-meta >/dev/null 2>&1; then
  echo "Brand-new cluster: first start without a root password, then lockdown."
  STARROCKS_ROOT_PASSWORD= docker compose up -d
  scripts/wait_healthy.sh
  scripts/lockdown.sh
  docker compose up -d --force-recreate   # now with the .env password
else
  docker compose up -d
fi
scripts/wait_healthy.sh
