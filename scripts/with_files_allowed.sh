#!/usr/bin/env bash
# Run an admin load that needs FILES(): blacklist off, run the command, blacklist on again, even if
# the command fails or is interrupted. Usage: scripts/with_files_allowed.sh scripts/load.sh sample
set -euo pipefail
cd "$(dirname "$0")/.."
trap 'scripts/sql_blacklist.sh on' EXIT
scripts/sql_blacklist.sh off
"$@"
