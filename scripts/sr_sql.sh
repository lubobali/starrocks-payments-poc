#!/usr/bin/env bash
# Run SQL in StarRocks as root, using the mysql client inside the container.
# The password comes from .env and is passed as MYSQL_PWD by name only (`-e MYSQL_PWD`),
# so it never appears on a command line, in `ps` or in shell history.
# Usage: scripts/sr_sql.sh -e "SELECT 1"     or     echo "SELECT 1;" | scripts/sr_sql.sh
set -euo pipefail
cd "$(dirname "$0")/.."
CONTAINER=pennyperfect-sr
if [[ -f .env ]]; then set -a; . ./.env; set +a; fi
export MYSQL_PWD="${STARROCKS_ROOT_PASSWORD:-}"
TTY=-i; [[ -t 0 && $# -eq 0 ]] && TTY=-it
exec docker exec $TTY -e MYSQL_PWD "$CONTAINER" mysql -h 127.0.0.1 -P 9030 -u root "$@"
