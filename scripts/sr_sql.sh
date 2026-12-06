#!/usr/bin/env bash
# Run SQL in StarRocks with the mysql client inside the container. Default user: root.
# The password is passed as MYSQL_PWD by name only (`-e MYSQL_PWD`), so it never appears on a
# command line, in `ps` or in shell history.
#   root:        password from .env (STARROCKS_ROOT_PASSWORD)
#   SR_USER=x:   password from .secrets/db_users.env (PW_x), made by scripts/create_users.py
# Usage: scripts/sr_sql.sh -e "SELECT 1"     or     echo "SELECT 1;" | scripts/sr_sql.sh
#        SR_USER=agent_0054 scripts/sr_sql.sh -e "SELECT * FROM pp_secure.sv_my_earnings"
set -euo pipefail
cd "$(dirname "$0")/.."
CONTAINER=pennyperfect-sr
USER_NAME=${SR_USER:-root}
if [[ "$USER_NAME" == root ]]; then
  if [[ -f .env ]]; then set -a; . ./.env; set +a; fi
  export MYSQL_PWD="${STARROCKS_ROOT_PASSWORD:-}"
else
  [[ "$USER_NAME" =~ ^[a-z0-9_]+$ ]] || { echo "bad SR_USER" >&2; exit 2; }
  MYSQL_PWD=$(grep "^PW_${USER_NAME}=" .secrets/db_users.env | cut -d= -f2-) ||
    { echo "no password for $USER_NAME in .secrets/db_users.env" >&2; exit 2; }
  export MYSQL_PWD
fi
TTY=-i; [[ -t 0 && $# -eq 0 ]] && TTY=-it
exec docker exec $TTY -e MYSQL_PWD "$CONTAINER" mysql -h 127.0.0.1 -P 9030 -u "$USER_NAME" "$@"
