#!/bin/zsh
# Set up the optional local provider stack (SearXNG + Crawl4AI) on macOS.
#
#   ./scripts/setup.sh [--proxy-port PORT] [--register-mcp]
#
# Generates fresh per-machine secrets in stack/.env and
# stack/searxng/settings.yml, builds and starts two containers bound to
# 127.0.0.1, and initialises the local data directory. With --register-mcp it
# also registers scripts/run-mcp.sh with any MCP-capable CLI found on PATH
# (`claude` and/or `codex`); without it, nothing outside this directory is
# changed.
set -euo pipefail

SCRIPT_DIR=${0:A:h}
HERMES_DIST_ROOT=${SCRIPT_DIR:h}
ENV_FILE="$HERMES_DIST_ROOT/stack/.env"
SETTINGS_FILE="$HERMES_DIST_ROOT/stack/searxng/settings.yml"
PROXY_PORT_VALUE=${PROXY_PORT:-7891}
REGISTER_MCP=0

while (( $# > 0 )); do
  case "$1" in
    --proxy-port)
      PROXY_PORT_VALUE=${2:?missing port after --proxy-port}
      shift 2
      ;;
    --register-mcp)
      REGISTER_MCP=1
      shift
      ;;
    *)
      print -u2 "Unknown option: $1"
      exit 2
      ;;
  esac
done

if [[ -t 0 ]]; then
  vared -p "Local proxy HTTP/mixed port [$PROXY_PORT_VALUE]: " -c INPUT_PORT
  [[ -n ${INPUT_PORT:-} ]] && PROXY_PORT_VALUE=$INPUT_PORT
fi
if ! [[ $PROXY_PORT_VALUE =~ '^[0-9]+$' ]] || (( PROXY_PORT_VALUE < 1 || PROXY_PORT_VALUE > 65535 )); then
  print -u2 "Invalid proxy port: $PROXY_PORT_VALUE"
  exit 2
fi

PYTHON_BIN=$(command -v python3 || true)
[[ -n $PYTHON_BIN ]] || { print -u2 "Python 3 is required."; exit 2; }
"$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)' || {
  print -u2 "Python 3.11 or newer is required."
  exit 2
}
command -v docker >/dev/null || { print -u2 "Docker Desktop is required."; exit 2; }
docker info >/dev/null 2>&1 || { print -u2 "Start Docker Desktop, then run setup.sh again."; exit 2; }
nc -z 127.0.0.1 "$PROXY_PORT_VALUE" >/dev/null 2>&1 || {
  print -u2 "No local proxy is listening on 127.0.0.1:$PROXY_PORT_VALUE. Enable your proxy client's HTTP/mixed port and TUN mode first."
  exit 2
}

CRAWL_TOKEN=$(openssl rand -hex 24)
SEARX_SECRET=$(openssl rand -hex 24)
umask 077
{
  print -r -- "PROXY_PORT=$PROXY_PORT_VALUE"
  print -r -- "CRAWL4AI_API_TOKEN=$CRAWL_TOKEN"
  print -r -- "SEARXNG_SECRET=$SEARX_SECRET"
  print -r -- "CRAWL4AI_ALLOW_CLASH_FAKEIP=true"
} > "$ENV_FILE"
sed -e "s/__PROXY_PORT__/$PROXY_PORT_VALUE/g" \
    -e "s/__SEARXNG_SECRET__/$SEARX_SECRET/g" \
    "$HERMES_DIST_ROOT/stack/searxng/settings.yml.template" > "$SETTINGS_FILE"
chmod 600 "$ENV_FILE" "$SETTINGS_FILE"

docker compose --project-directory "$HERMES_DIST_ROOT/stack" \
  --env-file "$ENV_FILE" -f "$HERMES_DIST_ROOT/stack/docker-compose.yml" up -d --build

export PYTHONPATH="$HERMES_DIST_ROOT"
"$PYTHON_BIN" -m hermes.cli --root "$HERMES_DIST_ROOT/data" init

if (( REGISTER_MCP )); then
  if command -v claude >/dev/null; then
    claude mcp remove -s user hermes >/dev/null 2>&1 || true
    claude mcp add -s user hermes -- "$HERMES_DIST_ROOT/scripts/run-mcp.sh"
  else
    print "claude CLI not found; skipped its MCP registration."
  fi
  if command -v codex >/dev/null; then
    codex mcp remove hermes >/dev/null 2>&1 || true
    codex mcp add hermes -- "$HERMES_DIST_ROOT/scripts/run-mcp.sh"
  else
    print "codex CLI not found; skipped its MCP registration."
  fi
else
  print "MCP registration skipped. Point your MCP client at: $HERMES_DIST_ROOT/scripts/run-mcp.sh"
fi

print "Hermes setup complete. Run: $HERMES_DIST_ROOT/scripts/verify.sh"
