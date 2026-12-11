#!/bin/zsh
set -euo pipefail

SCRIPT_DIR=${0:A:h}
HERMES_DIST_ROOT=${SCRIPT_DIR:h}
if [[ ! -f "$HERMES_DIST_ROOT/stack/.env" ]]; then
  print -u2 "Hermes is not configured. Run scripts/setup.sh first."
  exit 2
fi

set -a
source "$HERMES_DIST_ROOT/stack/.env"
set +a
export HERMES_ROOT="$HERMES_DIST_ROOT/data"
export PYTHONPATH="$HERMES_DIST_ROOT"
export HERMES_PROXY_URL="http://127.0.0.1:${PROXY_PORT}"
export HERMES_SEARXNG_URL="http://127.0.0.1:8899"
export HERMES_CRAWL4AI_URL="http://127.0.0.1:11235"
export HERMES_PROVIDER_TOKEN="$CRAWL4AI_API_TOKEN"

PYTHON_BIN=${HERMES_PYTHON:-$(command -v python3)}
exec "$PYTHON_BIN" -m mcp_server.server
