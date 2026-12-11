# Installing the optional provider stack (macOS)

The offline core (`pip install -e .`) needs nothing beyond Python 3.11+. This
page covers the optional search/capture stack.

## Prerequisites

- macOS with Docker Desktop installed and running.
- `python3 --version` reports 3.11 or newer.
- A local proxy client that exposes an HTTP or mixed port on `127.0.0.1` and
  runs in TUN mode with a fake-IP range of `198.18.0.0/15`. Hermes checks the
  routing table for this before any provider call and refuses to run without
  it. The port is whatever your client uses; `7891` is only the default
  prompt value.

## Steps

1. Clone the repository and `cd` into it.
2. `chmod +x scripts/*.sh`
3. `./scripts/setup.sh` and enter your proxy port when asked
   (non-interactive: `./scripts/setup.sh --proxy-port <port> </dev/null`).
   The first run builds the patched Crawl4AI image, which takes a while.
4. `./scripts/verify.sh`. It runs `doctor --providers`, one real search and
   one capture of `https://example.com/`, and prints
   `Hermes provider verification passed.` only if all of them succeed.
5. Optional: connect an MCP client to `scripts/run-mcp.sh`. Either rerun
   `./scripts/setup.sh --register-mcp` (registers with the `claude` and/or
   `codex` CLI if found), or add `scripts/run-mcp.sh` as a stdio server in
   your client's own configuration.

## What setup.sh writes

- `stack/.env`: proxy port, a random Crawl4AI API token and a random SearXNG
  secret.
- `stack/searxng/settings.yml`: generated from
  `stack/searxng/settings.yml.template`.
- `data/`: the Hermes index and project files.

The two generated files are created with mode 600 and are Git-ignored. They
belong to one machine; do not copy them elsewhere. Rerunning `setup.sh`
rotates both secrets and recreates the containers.

## Ports

| Service  | Host binding         |
|----------|----------------------|
| SearXNG  | `127.0.0.1:8899`     |
| Crawl4AI | `127.0.0.1:11235`    |
| Proxy    | `127.0.0.1:<your port>` (provided by your proxy client) |

The containers reach the host proxy through `host.docker.internal`. Neither
container port is published on a non-loopback interface.
