#!/bin/zsh
set -euo pipefail

SCRIPT_DIR=${0:A:h}
HERMES_DIST_ROOT=${SCRIPT_DIR:h}
[[ -f "$HERMES_DIST_ROOT/stack/.env" ]] || { print -u2 "Run setup.sh first."; exit 2; }
set -a
source "$HERMES_DIST_ROOT/stack/.env"
set +a
export PYTHONPATH="$HERMES_DIST_ROOT"
export HERMES_PROXY_URL="http://127.0.0.1:${PROXY_PORT}"
export HERMES_SEARXNG_URL=http://127.0.0.1:8899
export HERMES_CRAWL4AI_URL=http://127.0.0.1:11235
export HERMES_PROVIDER_TOKEN="$CRAWL4AI_API_TOKEN"
PYTHON_BIN=${HERMES_PYTHON:-$(command -v python3)}
DATA_ROOT="$HERMES_DIST_ROOT/data"

"$PYTHON_BIN" -m hermes.cli --root "$DATA_ROOT" doctor --providers
"$PYTHON_BIN" -m hermes.cli --root "$DATA_ROOT" project create verify-scratch --title "Hermes verification"
"$PYTHON_BIN" -m hermes.cli --root "$DATA_ROOT" provider search verify-scratch --query "Hermes verification" --max-results 3 --allow-network
"$PYTHON_BIN" -m hermes.cli --root "$DATA_ROOT" provider capture verify-scratch --url https://example.com/ --allow-network
print "Hermes provider verification passed."
