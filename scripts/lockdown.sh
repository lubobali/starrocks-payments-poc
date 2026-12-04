#!/usr/bin/env bash
# First-minute lockdown: give root a strong random password (stored only in .env, mode 600),
# then prove that a login with an empty password is refused.
set -euo pipefail
cd "$(dirname "$0")/.."
CONTAINER=pennyperfect-sr
touch .env && chmod 600 .env
empty_root_works() {
  docker exec -e MYSQL_PWD= "$CONTAINER" mysql -h 127.0.0.1 -P 9030 -u root -e "SELECT 1" >/dev/null 2>&1
}
set_root_password() {  # SQL goes through stdin, never a command-line argument
  printf "SET PASSWORD = PASSWORD('%s');\n" "$1" |
    docker exec -i -e MYSQL_PWD= "$CONTAINER" mysql -h 127.0.0.1 -P 9030 -u root
}
if ! grep -q '^STARROCKS_ROOT_PASSWORD=.\+' .env; then
  PW=$(openssl rand -base64 33 | tr -d '/+=\n' | cut -c1-32)
  grep -v '^STARROCKS_ROOT_PASSWORD=' .env > .env.tmp || true
  echo "STARROCKS_ROOT_PASSWORD=$PW" >> .env.tmp && mv .env.tmp .env && chmod 600 .env
  set_root_password "$PW"
  unset PW
  echo "Root password set (stored in .env only)."
elif empty_root_works; then
  # The cluster was rebuilt (fresh metadata) but .env still has the password: apply it again.
  PW=$(grep '^STARROCKS_ROOT_PASSWORD=' .env | cut -d= -f2-)
  set_root_password "$PW"
  unset PW
  echo "Root accepted an empty password (fresh cluster): .env password applied again."
else
  echo "Root password already set and in .env, not changing it."
fi
echo "Check 1: empty password must be refused..."
if empty_root_works; then
  echo "FAIL: root accepts an empty password" >&2; exit 1
fi
echo "  refused (good)"
echo "Check 2: the .env password works..."
scripts/sr_sql.sh -N -e "SELECT current_version()"
