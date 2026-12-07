#!/usr/bin/env bash
# Superset start-up (card 9.3): metadata schema, the admin login from the environment (never a
# command-line argument), default roles and permissions, then the web server.
set -euo pipefail
superset db upgrade
python /app/pp/create_admin.py
superset init
exec /app/docker/entrypoints/run-server.sh
