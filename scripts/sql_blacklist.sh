#!/usr/bin/env bash
# SQL blacklist for the FILES() table function (card 3.2, docs/security-model.md).
# In StarRocks 4.1.8 FILES() has no privilege of its own, so the blacklist is an extra layer on top
# of "no untrusted person gets a SQL login". It blocks everyone, root too, so admin loads turn it off
# for the load only (scripts/with_files_allowed.sh). enable_sql_blacklist is an FE setting, not a
# session variable: a user cannot switch it off. Known limit: docs/security-model.md.
# Usage: scripts/sql_blacklist.sh on | off | status
set -euo pipefail
cd "$(dirname "$0")/.."
PATTERN='(?i)\bfiles\s*\('
has_rule() { scripts/sr_sql.sh -N -B -e "SHOW SQLBLACKLIST" | cut -f2- | grep -qF 'files\\s*\\('; }
case "${1:-status}" in
  on)
    has_rule || printf 'ADD SQLBLACKLIST "%s";\n' "${PATTERN//\\/\\\\}" | scripts/sr_sql.sh
    scripts/sr_sql.sh -e "ADMIN SET FRONTEND CONFIG ('enable_sql_blacklist' = 'true')"
    echo "SQL blacklist on (FILES() blocked)" ;;
  off)
    scripts/sr_sql.sh -e "ADMIN SET FRONTEND CONFIG ('enable_sql_blacklist' = 'false')"
    echo "SQL blacklist off (FILES() allowed) - turn it on again after the load" ;;
  status)
    scripts/sr_sql.sh -N -B -e "ADMIN SHOW FRONTEND CONFIG LIKE 'enable_sql_blacklist'" | cut -f1,3
    scripts/sr_sql.sh -e "SHOW SQLBLACKLIST" ;;
  *) echo "usage: $0 on|off|status" >&2; exit 2 ;;
esac
