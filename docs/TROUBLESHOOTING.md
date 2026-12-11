# Troubleshooting

All commands below assume the repository root as the working directory.

**`local proxy is not reachable on 127.0.0.1:<port>`**
Check the HTTP/mixed port in your proxy client and make sure it is running,
then rerun `./scripts/setup.sh --proxy-port <actual port>`. Hermes will not
switch to direct connections.

**`protected route check failed`**
The proxy port may be open while TUN mode is off or the route changed. Run
`route -n get 1.1.1.1`: Hermes expects a `utun*` interface and a gateway in
`198.18.0.0/15`. Fix the TUN setup and try again; Hermes does not bypass this
check.

**`local SearXNG is not reachable on 127.0.0.1:8899`**
Start Docker Desktop, then check the containers:

```zsh
docker compose --project-directory stack --env-file stack/.env \
  -f stack/docker-compose.yml ps
```

**`local page capture provider is not reachable on 127.0.0.1:11235`**
Same `docker compose ... ps` command. On the first run the Crawl4AI image may
still be building; wait for it to finish and rerun `./scripts/verify.sh`.

**Crawl4AI image build fails in a `patch_crawl4ai_*.py` step**
The patches match exact source lines in the pinned image. If you changed the
image digest in `stack/Dockerfile.crawl4ai`, revert it or update the patch
markers.

**`SearXNG returned no queueable results; upstream engines unavailable: ...`**
Every engine stage was blocked or empty. The message lists which engines
failed and why. You can try a different plan with
`HERMES_SEARXNG_ENGINE_STAGES` (for example `default;wikipedia,wikidata`).

**CAPTCHA, rate limiting or a challenge page**
That is the upstream site's boundary, not a local failure. Do not retry in a
loop. Keep the URL, look for another official page from the same source, or
open it manually and register the saved file with `hermes source add-file`.

**MCP client does not show the `hermes.*` tools**
Restart the client after registering. Check that the registered command
points at this checkout's `scripts/run-mcp.sh`, and that `stack/.env` exists
(the script exits with "Hermes is not configured" otherwise).
