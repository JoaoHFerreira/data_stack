#!/usr/bin/env bash
# Starts the server of the portal on this repository, and opens every real table in the page.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PORTAL_PORT="${PORTAL_PORT:-18100}"
export VITE_PORTAL_URL="http://localhost:$PORTAL_PORT"
if curl --silent --output /dev/null "$VITE_PORTAL_URL"; then
  echo "port $PORTAL_PORT is in use: choose another with PORTAL_PORT" >&2
  exit 1
fi
server/.venv/bin/portal-server &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
if ! curl --silent --fail --retry 30 --retry-delay 1 --retry-connrefused --output /dev/null \
  "$VITE_PORTAL_URL/api/health"; then
  echo "the server did not start" >&2
  exit 1
fi
npx --no-install vitest run --dir integration
