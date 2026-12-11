# Hermes Evidence Engine

Hermes is a local-first evidence engine for research workflows that need source
text, provenance, search, and repeatable review instead of shallow summaries.

It keeps a project-local SQLite/FTS5 index and works in explicit stages:

1. register local files, or queue public URLs without fetching them;
2. normalize and ingest source text (raw copy + normalized Markdown + SHA-256);
3. search the indexed corpus offline; and
4. export a reviewable project bundle (JSON manifest or Markdown).

Network access is optional and fail-closed. The only way Hermes touches the
public web is through two self-hosted services on loopback (SearXNG for search,
Crawl4AI for page capture), and only when the caller passes an explicit
`--allow-network` / `allow_network=true` and the host passes the route and
proxy checks described below. There is no fallback to a hosted search,
reader, scraping, or AI API.

Extracted from a private working setup; data, private configuration and
domain-specific modules are not included. Built with AI coding agents in the
loop; design, review and acceptance by the author.

## Requirements

- Python 3.11 or newer. The core package has no third-party dependencies.
  PDF text extraction uses `pypdf` when it is installed
  (`pip install -e '.[pdf]'`); otherwise the PDF is preserved and a
  placeholder text is indexed.
- Optional provider stack only: macOS, Docker Desktop, and a local HTTP/mixed
  proxy that runs in TUN mode (see [Network gates](#network-gates)).

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

This installs two console scripts: `hermes` (CLI) and `hermes-mcp` (MCP stdio
server).

## Offline demo

```bash
export HERMES_ROOT="$PWD/.demo"
hermes init
hermes project create demo --title "Evidence demo"
hermes source add-file demo --path examples/input/public-notice.md --kind md
hermes ingest demo --source 1
hermes search demo "review"
hermes export demo --format markdown
```

The database lives at `$HERMES_ROOT/data/hermes.sqlite`; raw copies,
normalized text and exports live under `$HERMES_ROOT/data/projects/<slug>/`.
`data/` is ignored by Git. Do not commit real source collections.

Other offline commands: `hermes source enqueue-url <project> --url <url>`
(queues a URL, never fetches it), `hermes queue list <project>`,
`hermes session note <project> --site <site> --status <status>` (records a
manual-login session note), `hermes doctor --offline`, `hermes policy show`,
and `hermes policy scan <path>`. Add `--json` before the subcommand for
machine-readable output.

## What the code does

Each item points to where it is implemented and tested.

- **Full-text search with CJK support.** The FTS5 table uses the `trigram`
  tokenizer, so substring search works for Chinese and English. When the FTS
  query finds nothing (for example a two-character Chinese word, which a
  trigram index cannot match), Hermes falls back to an escaped `LIKE` scan
  over title and body. User queries are
  quoted before they reach `MATCH`, so punctuation such as `C++`, `foo:bar` or
  an unbalanced quote does not raise an FTS5 syntax error; `--raw` passes FTS5
  syntax through on purpose. (`hermes/store.py`; `tests/test_store_hardening.py`)
- **Index migration.** An older index built with the default `unicode61`
  tokenizer is rebuilt as `trigram` on first write, after a backup copy
  (`hermes.sqlite.pre-trigram.bak`) is written next to the database.
  (`hermes/store.py`; `TrigramMigrationTests`)
- **Concurrency.** Connections use WAL mode and a 30 s busy timeout, so a
  read is not blocked by an open write. Every CLI/MCP-scale connection is
  closed after its transaction. (`hermes/store.py`; `WalConcurrencyTests`,
  `ManagedConnectionTests`)
- **URL policy.** Only `http`/`https` URLs are accepted. `localhost`, `.local`,
  private, link-local, multicast and loopback IP literals, literal addresses in
  `198.18.0.0/15`, and a list of hosted search/reader/scraper markers are
  rejected before anything is stored. (`hermes/policy.py`; `tests/test_policy.py`,
  `tests/test_policy_hardening.py`)
- **Static self-check.** `hermes policy scan <path>` looks through source and
  docs for forbidden remote markers and direct-fetch code patterns (a
  hard-coded HTTPS call through `requests`, `httpx`, `fetch` or `axios`, or
  any `urlopen` call from `urllib.request`).
  (`hermes/policy.py`; `test_static_scan_finds_direct_remote_fallbacks`)
- **Ingest.** `md`, `txt`, `note`, `html` (scripts and styles stripped) and
  `pdf` sources are copied, hashed with SHA-256, normalized to Markdown with a
  front-matter header (title, source id, kind, origin), and indexed. (`hermes/normalize.py`,
  `hermes/intake.py`, `hermes/store.py`; `tests/test_store.py`)
- **Provider search.** Queries go to the local SearXNG JSON API in small,
  bounded engine stages; the search stops at the first stage that returns
  usable results, and result URLs pass the URL policy before being queued.
  CJK and non-CJK queries use different stage orders. The plan can be
  overridden with `HERMES_SEARXNG_ENGINE_STAGES` (semicolon-separated stages;
  `default` means SearXNG's own defaults). (`hermes/provider.py`;
  `tests/test_provider_hardening.py`)
- **Provider capture.** A URL is sent to the local Crawl4AI `/crawl` endpoint
  with a bearer token, and the returned Markdown is stored and indexed as an
  artifact. Transient failures (HTTP 429/5xx, connection errors, timeouts,
  non-JSON or empty bodies) are retried up to three times with exponential
  backoff; policy refusals and other 4xx responses are not retried.
  (`hermes/provider.py`; `tests/test_provider.py`,
  `tests/test_provider_hardening.py`)
- **MCP server.** A stdio JSON-RPC server that accepts both JSON Lines and
  `Content-Length` framed messages, replies in the framing the client used,
  skips malformed frames instead of crashing, and does not hang on truncated
  input. (`mcp_server/server.py`; `tests/test_server.py`)

## Network gates

`hermes provider search`, `hermes provider capture` and the matching MCP tools
refuse to run unless all of these hold:

1. the caller passed `--allow-network` (CLI) or `allow_network: true` (MCP);
2. the host route check passes: `route -n get 1.1.1.1` reports a gateway in
   `198.18.0.0/15` on a `utun*` interface, which is what a TUN-mode proxy
   client in fake-IP mode looks like on macOS. This check reads the routing
   table only; it sends no traffic;
3. the local proxy port (`HERMES_PROXY_URL`) accepts a TCP connection; and
4. the SearXNG or Crawl4AI port accepts a TCP connection.

All configured endpoints must be plain `http://127.0.0.1:<port>` or
`http://localhost:<port>` URLs with no credentials, path, query or fragment.
Anything else is rejected at startup (`hermes/policy.py::local_endpoint`;
`tests/test_endpoints.py`).

`hermes doctor --providers` reports these checks without touching the public
network; `--offline` overrides it and probes nothing.

## Optional local provider stack (macOS)

`stack/` contains a Docker Compose file for the two loopback services:

- SearXNG, pinned by image digest, published on `127.0.0.1:8899`, with all
  outgoing requests sent through the host proxy.
- Crawl4AI, pinned by image digest, published on `127.0.0.1:11235`, built with
  three small patches applied at image build time:
  `patch_crawl4ai_upstream_proxy.py` forces Crawl4AI's outbound tunnel through
  the host proxy with a `CONNECT` and no direct-dial fallback;
  `patch_crawl4ai_fakeip.py` lets a hostname that resolves into the TUN
  fake-IP range pass Crawl4AI's SSRF guard (literal addresses in that range
  stay blocked); `patch_crawl4ai_redis.py` moves the bundled Redis working
  directory to `/tmp`.

Setup:

```zsh
chmod +x scripts/*.sh
./scripts/setup.sh                    # asks for the local proxy port, default 7891
./scripts/setup.sh --proxy-port 7891 </dev/null   # non-interactive
./scripts/verify.sh
```

`setup.sh` writes fresh random secrets to `stack/.env` and
`stack/searxng/settings.yml` (both mode 600 and Git-ignored), builds and starts
the containers, and initialises `./data`. With `--register-mcp` it also
registers `scripts/run-mcp.sh` with the `claude` and/or `codex` CLI if they are
on `PATH`; without that flag it changes nothing outside the repository.
`verify.sh` runs `doctor --providers`, one real search, and one capture of
`https://example.com/`.

See [docs/INSTALL.md](docs/INSTALL.md) and
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## MCP

Run the stdio server directly:

```bash
HERMES_ROOT="$PWD/.demo" hermes-mcp
```

or, after `setup.sh`, use `scripts/run-mcp.sh`, which loads `stack/.env` and
the provider endpoints. Tools exposed: `hermes.health`, `hermes.policy_get`,
`hermes.project_create`, `hermes.source_add_file`, `hermes.source_enqueue_url`,
`hermes.ingest_source`, `hermes.search`, `hermes.export_bundle`,
`hermes.provider_health`, `hermes.provider_search_queue`,
`hermes.provider_capture_url`.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `HERMES_ROOT` | current directory | Root that holds `data/` |
| `HERMES_PROXY_URL` | `http://127.0.0.1:7891` | Local proxy that must be reachable before provider calls |
| `HERMES_SEARXNG_URL` | `http://127.0.0.1:8899` | Local SearXNG |
| `HERMES_CRAWL4AI_URL` | `http://127.0.0.1:11235` | Local Crawl4AI |
| `HERMES_PROVIDER_TOKEN` | unset | Crawl4AI bearer token (`HERMES_PAGE_PROVIDER_TOKEN` also accepted; on macOS the Keychain item `hermes-page-provider-token` is tried last) |
| `HERMES_SEARXNG_ENGINE_STAGES` | built-in plan | Override the SearXNG engine stages |
| `HERMES_MCP_READ_TIMEOUT` | `30` (seconds) | Cap on reading one MCP message body |

`config/policy.yaml` documents the defaults. The runtime does not parse it;
the values above come from code defaults and environment variables.

## Tests

```bash
python -m unittest discover -s tests -v
python -m hermes.cli policy scan .
```

70 unit tests, standard library only. Network, route and provider calls are
mocked; the tests never contact the internet or need Docker.

## Limitations

- The provider path is macOS-only in practice: the route check calls the BSD
  `route` command and expects a `utun*` interface and a `198.18.0.0/15`
  gateway. On other systems, or without a TUN-mode proxy, provider calls are
  refused (by design, they do not fall back to direct access).
- The Compose stack and the scripts have been checked statically
  (`docker compose config`, `zsh -n`). The containers are not started by the
  test suite, and the Crawl4AI patches depend on the internals of the pinned
  image digest; a different Crawl4AI version will likely make the build fail
  loudly rather than run unpatched.
- `policy.yaml` is documentation only; there is no YAML parser in the runtime.
- PDF text extraction is plain `pypdf` text; no OCR, no layout handling.
- No embedding/vector search and no relevance ranking (results come back in
  FTS5 match order; free-text terms are ANDed), no deduplication across
  projects, no automatic login handling (manual login
  sessions are only recorded as notes).
- Search snippets are leads, not evidence; only captured or registered
  artifacts are meant to be cited.

## Changes since 0.1.0

- The provider adapter is now concrete: SearXNG + Crawl4AI behind a local
  proxy, with a Compose stack, setup/verify/run scripts and docs. The generic
  `HERMES_PROVIDER_MODE`, `HERMES_SEARCH_PROVIDER_URL` and
  `HERMES_CAPTURE_PROVIDER_URL` variables are replaced by `HERMES_PROXY_URL`,
  `HERMES_SEARXNG_URL` and `HERMES_CRAWL4AI_URL`.
- Provider calls now also require the protected-route check; literal
  `198.18.0.0/15` URLs are rejected.
- Staged SearXNG engine fallback with a per-call override, and a clear error
  when every stage is unavailable.
- Endpoint validation shared by all three local services (configurable ports,
  loopback only).

## License

MIT. See [LICENSE](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md) for the
public-data boundary.
