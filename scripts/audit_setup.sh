#!/usr/bin/env bash
# Install the official AuditLoader plugin, so every audit event lands in
# starrocks_audit_db__.starrocks_audit_tbl__ (sql/09_audit.sql). Safe to re-run.
# Docs: https://docs.starrocks.io/docs/administration/management/audit_loader/
# - The zip is the official download, pinned by SHA-256 (version 5.0.0, checked Dec 5, 2026).
# - The plugin logs in as pp_audit_loader (INSERT on the audit table only), password from
#   .secrets/db_users.env. The plugin keeps it in plugin.conf inside the FE plugin folder (a named
#   volume): readable by anyone with shell access to the FE host, like every FE config file.
set -euo pipefail
cd "$(dirname "$0")/.."
URL=https://releases.starrocks.io/resources/auditloader.zip
SHA256=cd2a8aceb7943675192e80d7a6d02d675170ab3beba2d0d2f49b5bc8955a8ea2
if scripts/sr_sql.sh -N -B -e "SHOW PLUGINS" | grep -q AuditLoader; then
  echo "AuditLoader already installed"; exit 0
fi
TMP=$(mktemp -d); chmod 700 "$TMP"
trap 'rm -rf "$TMP"; docker exec pennyperfect-sr rm -f /tmp/auditloader.zip' EXIT
curl -fsSL -m 60 -o "$TMP/dl.zip" "$URL"
echo "$SHA256  $TMP/dl.zip" | shasum -a 256 -c - >/dev/null || { echo "checksum mismatch: not installing" >&2; exit 1; }
mkdir "$TMP/p" && unzip -q "$TMP/dl.zip" -d "$TMP/p"
PW=$(grep '^PW_pp_audit_loader=' .secrets/db_users.env | cut -d= -f2-)
[[ -n "$PW" ]] || { echo "run scripts/create_users.py first" >&2; exit 1; }
sed -i '' -e "s|^user=.*|user=pp_audit_loader|" -e "s|^password=.*|password=$PW|" \
          -e "s|^database=.*|database=starrocks_audit_db__|" -e "s|^table=.*|table=starrocks_audit_tbl__|" \
          "$TMP/p/plugin.conf"
unset PW
(cd "$TMP/p" && zip -q ../auditloader.zip auditloader.jar plugin.conf plugin.properties)
docker cp -q "$TMP/auditloader.zip" pennyperfect-sr:/tmp/auditloader.zip
scripts/sr_sql.sh -e 'INSTALL PLUGIN FROM "/tmp/auditloader.zip"'
scripts/sr_sql.sh -e "SHOW PLUGINS\G" | grep -E "Name|Version|Status" | grep -A2 AuditLoader
