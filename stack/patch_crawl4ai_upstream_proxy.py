"""Force Crawl4AI's validated outbound tunnel through a local host proxy.

The destination remains SSRF-pinned by Crawl4AI. This patch changes only the
dial path and deliberately provides no direct-dial fallback.
"""

from pathlib import Path


PATH = Path("/app/egress_proxy.py")


def replace_once(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise SystemExit(f"Expected one patch marker, found {text.count(old)}: {old[:80]!r}")
    return text.replace(old, new, 1)


text = PATH.read_text()
text = replace_once(
    text,
    "import asyncio\nimport logging\nfrom urllib.parse import urlsplit\n",
    "import asyncio\nimport logging\nimport os\nfrom urllib.parse import urlsplit\n",
)
text = replace_once(
    text,
    "_MAX_HEADER_BYTES = 64 * 1024\n",
    '''_MAX_HEADER_BYTES = 64 * 1024

_UPSTREAM_PROXY_ENV = "CRAWL4AI_UPSTREAM_PROXY"
_REQUIRE_UPSTREAM_PROXY = os.environ.get(
    "CRAWL4AI_REQUIRE_UPSTREAM_PROXY", "true"
).lower() == "true"


def _upstream_proxy_endpoint() -> tuple[str, int]:
    """Return the one allowed host-local proxy endpoint or fail closed."""
    if not _REQUIRE_UPSTREAM_PROXY:
        raise RuntimeError("direct Crawl4AI egress is disabled in this image")
    raw = os.environ.get(_UPSTREAM_PROXY_ENV, "")
    parsed = urlsplit(raw)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "host.docker.internal"}
        or parsed.port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError(
            "CRAWL4AI_UPSTREAM_PROXY must be an HTTP URL on 127.0.0.1 or host.docker.internal with an explicit port"
        )
    return parsed.hostname, parsed.port


def _authority(host: str, port: int) -> str:
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{port}"
''',
)
text = replace_once(
    text,
    '''    async def start(self) -> str:
        self._server = await asyncio.start_server(self._handle, self._host, self._port)
''',
    '''    async def start(self) -> str:
        _upstream_proxy_endpoint()
        self._server = await asyncio.start_server(self._handle, self._host, self._port)
''',
)
text = replace_once(
    text,
    '''            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(pin.ip, int(port_s)), timeout=30
            )
''',
    '''            up_reader, up_writer = await self._open_upstream_tunnel(
                pin.ip, int(port_s)
            )
''',
)
text = replace_once(
    text,
    '''            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(pin.ip, port), timeout=30
            )
''',
    '''            up_reader, up_writer = await self._open_upstream_tunnel(
                pin.ip, port
            )
''',
)
text = replace_once(
    text,
    "    # ─────────────────────────── helpers ───────────────────────────\n",
    '''    async def _open_upstream_tunnel(self, pinned_ip: str, port: int):
        """CONNECT to the already-pinned IP through the proxy, never directly."""
        proxy_host, proxy_port = _upstream_proxy_endpoint()
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(proxy_host, proxy_port), timeout=10
        )
        authority = _authority(pinned_ip, port)
        request = (
            f"CONNECT {authority} HTTP/1.1\\r\\n"
            f"Host: {authority}\\r\\n"
            "Proxy-Connection: keep-alive\\r\\n\\r\\n"
        ).encode("latin-1")
        try:
            writer.write(request)
            await writer.drain()
            status_line = await asyncio.wait_for(reader.readline(), timeout=10)
            parts = status_line.split(None, 2)
            if len(parts) < 2 or not parts[1].isdigit() or not parts[1].startswith(b"2"):
                raise ConnectionError("upstream proxy rejected CONNECT")
            total = len(status_line)
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=10)
                total += len(line)
                if line in (b"\\r\\n", b"\\n", b""):
                    break
                if total > _MAX_HEADER_BYTES:
                    raise ConnectionError("upstream proxy response headers too large")
            return reader, writer
        except Exception:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            raise

    # ─────────────────────────── helpers ───────────────────────────
''',
)

if "asyncio.open_connection(pin.ip" in text:
    raise SystemExit("Direct pinned-IP dial remains after patch")
if "CRAWL4AI_UPSTREAM_PROXY" not in text or "_open_upstream_tunnel" not in text:
    raise SystemExit("Upstream proxy fail-closed patch was not installed")

PATH.write_text(text)
