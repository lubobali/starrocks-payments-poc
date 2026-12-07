#!/usr/bin/env bash
# Wait until a local URL answers 200, or fail after N seconds (default 120). Used by make bi-up.
#   scripts/wait_http.sh http://127.0.0.1:8089/health 180
set -euo pipefail
url=$1
limit=${2:-120}
start=$SECONDS
until curl -sf -o /dev/null "$url"; do
  if (( SECONDS - start >= limit )); then
    echo "no answer from $url after ${limit} s" >&2
    exit 1
  fi
  sleep 3
done
echo "up: $url ($(( SECONDS - start )) s)"
