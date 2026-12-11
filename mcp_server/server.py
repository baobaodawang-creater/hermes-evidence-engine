from __future__ import annotations

import json
import os
import select
import sys
import time
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from hermes import __version__, store
from hermes.export import export_project
from hermes.intake import ingest_source
from hermes.policy import assert_url_can_be_queued, default_policy, resolve_root
from hermes.provider import capture_local_page, provider_health, search_local_searxng


TOOLS = [
    {
        "name": "hermes.health",
        "description": "Return Hermes root, version, and offline policy state.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "hermes.policy_get",
        "description": "Return the current fail-closed policy.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "hermes.project_create",
        "description": "Create or update a Hermes project.",
        "inputSchema": {"type": "object", "properties": {"slug": {"type": "string"}, "title": {"type": "string"}}, "required": ["slug", "title"]},
    },
    {
        "name": "hermes.source_add_file",
        "description": "Register a local evidence file. Does not fetch URLs.",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}, "path": {"type": "string"}, "kind": {"type": "string"}},
            "required": ["project", "path", "kind"],
        },
    },
    {
        "name": "hermes.source_enqueue_url",
        "description": "Queue a public URL without fetching it.",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}, "url": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["project", "url"],
        },
    },
    {
        "name": "hermes.ingest_source",
        "description": "Normalize an already registered local file source.",
        "inputSchema": {"type": "object", "properties": {"project": {"type": "string"}, "source": {"type": "number"}}, "required": ["project", "source"]},
    },
    {
        "name": "hermes.search",
        "description": "Search normalized local artifacts with SQLite FTS. Plain queries are escaped (safe for punctuation/CJK); set raw=true for advanced FTS5 syntax.",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}, "query": {"type": "string"}, "limit": {"type": "number"}, "raw": {"type": "boolean"}},
            "required": ["project", "query"],
        },
    },
    {
        "name": "hermes.export_bundle",
        "description": "Export project manifest or markdown summary.",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}, "format": {"type": "string"}},
            "required": ["project"],
        },
    },
    {
        "name": "hermes.provider_health",
        "description": "Check local-search-stack loopback health without public probing.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "hermes.provider_search_queue",
        "description": "Search via local-search-stack and queue result URLs. Requires allow_network=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "query": {"type": "string"},
                "max_results": {"type": "number"},
                "allow_network": {"type": "boolean"},
            },
            "required": ["project", "query", "allow_network"],
        },
    },
    {
        "name": "hermes.provider_capture_url",
        "description": "Capture page body through the local provider and index it. Requires allow_network=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "url": {"type": "string"},
                "allow_network": {"type": "boolean"},
            },
            "required": ["project", "url", "allow_network"],
        },
    },
]


# Transport-layer sentinels. _EOF stops the loop (stream closed / unrecoverable
# framing); _SKIP drops one malformed frame but keeps the server alive.
_EOF = object()
_SKIP = object()
_STREAM_BUFFERS: WeakKeyDictionary[Any, bytearray] = WeakKeyDictionary()
_OUTPUT_FRAMING = "content-length"

# Wall-clock cap on reading a single message body, so a truncated frame (a
# Content-Length larger than the bytes that actually arrive) can never hang the
# server forever. Overridable for tests via HERMES_MCP_READ_TIMEOUT.
def _read_timeout() -> float:
    try:
        return float(os.environ.get("HERMES_MCP_READ_TIMEOUT", "30"))
    except (TypeError, ValueError):
        return 30.0


def main() -> None:
    while True:
        try:
            message = read_message()
        except Exception as exc:  # last-resort: a transport bug must not kill the loop hard
            sys.stderr.write(f"hermes-mcp: read error: {exc}\n")
            sys.stderr.flush()
            break
        if message is _EOF:
            break
        if message is _SKIP:
            continue
        try:
            response = handle_message(message)  # type: ignore[arg-type]
        except Exception as exc:  # handlers already wrap tool errors; this is a backstop
            sys.stderr.write(f"hermes-mcp: handler error: {exc}\n")
            sys.stderr.flush()
            continue
        if response is not None:
            try:
                write_message(response)
            except BrokenPipeError:
                break
            except Exception as exc:
                sys.stderr.write(f"hermes-mcp: write error: {exc}\n")
                sys.stderr.flush()
                break


def _buffer_for(stream: Any) -> bytearray:
    return _STREAM_BUFFERS.setdefault(stream, bytearray())


def _read_chunk(stream: Any, timeout: float | None) -> bytes | None:
    try:
        fd = stream.fileno()
    except (OSError, ValueError, AttributeError):
        data = stream.read()
        return data or None
    ready, _, _ = select.select([fd], [], [], timeout)
    if not ready:
        return None
    return os.read(fd, 65536) or None


def _fill_buffer(
    stream: Any,
    buffer: bytearray,
    min_size: int,
    timeout: float | None,
) -> bool:
    """Fill ``buffer`` to at least ``min_size`` bytes.

    ``timeout=None`` waits indefinitely for the first byte of a new frame. Once
    a frame has started, callers pass the bounded body/header timeout so a
    truncated client write still cannot hang the server forever.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    while len(buffer) < min_size:
        budget = None if deadline is None else deadline - time.monotonic()
        if budget is not None and budget <= 0:
            return False
        data = _read_chunk(stream, budget)
        if not data:
            return False
        buffer.extend(data)
    return True


def _read_headers(stream: Any, buffer: bytearray, timeout: float) -> bytes | None:
    """Read and remove one MCP header block from ``buffer``."""
    deadline = time.monotonic() + timeout
    while True:
        marker = buffer.find(b"\r\n\r\n")
        marker_len = 4
        if marker < 0:
            marker = buffer.find(b"\n\n")
            marker_len = 2
        if marker >= 0:
            raw_headers = bytes(buffer[:marker])
            del buffer[: marker + marker_len]
            return raw_headers
        budget = deadline - time.monotonic()
        if budget <= 0:
            return None
        data = _read_chunk(stream, budget)
        if not data:
            return None
        buffer.extend(data)


def _read_json_line(stream: Any, buffer: bytearray, timeout: float) -> bytes | None:
    """Read and remove one newline-delimited JSON-RPC message."""
    deadline = time.monotonic() + timeout
    while True:
        marker = buffer.find(b"\n")
        if marker >= 0:
            raw = bytes(buffer[:marker]).rstrip(b"\r")
            del buffer[: marker + 1]
            if raw.strip():
                return raw
            continue
        budget = deadline - time.monotonic()
        if budget <= 0:
            return None
        data = _read_chunk(stream, budget)
        if not data:
            return None
        buffer.extend(data)


def _decode_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except (json.JSONDecodeError, ValueError) as exc:
        sys.stderr.write(f"hermes-mcp: dropping frame with invalid JSON: {exc}\n")
        sys.stderr.flush()
        return _SKIP


def read_message(stream: Any = None) -> Any:
    """Read one framed JSON-RPC message.

    Returns the decoded dict, ``_EOF`` when the stream is closed/unrecoverable,
    or ``_SKIP`` for a malformed-but-recoverable frame (so the caller keeps
    serving instead of crashing or treating it as end-of-stream).
    """
    global _OUTPUT_FRAMING
    if stream is None:
        stream = sys.stdin.buffer
    buffer = _buffer_for(stream)
    # An MCP stdio child may sit unused for minutes before the first tool call.
    # Idle time between complete messages is not a transport failure; only EOF
    # should close the server here.
    if not _fill_buffer(stream, buffer, 1, None):
        return _EOF

    # MCP clients may send one JSON object per line or LSP-style Content-Length
    # frames. Detect framing from the first byte of each buffered message.
    while buffer and buffer[0] in b" \t\r\n":
        del buffer[0]
    if not buffer and not _fill_buffer(stream, buffer, 1, None):
        return _EOF
    if buffer[0] in (ord("{"), ord("[")):
        _OUTPUT_FRAMING = "newline"
        raw = _read_json_line(stream, buffer, _read_timeout())
        return _EOF if raw is None else _decode_json(raw)

    _OUTPUT_FRAMING = "content-length"
    headers: dict[str, str] = {}
    raw_headers = _read_headers(stream, buffer, _read_timeout())
    if raw_headers is None:
        return _EOF
    for line in raw_headers.decode("ascii", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        key, _, value = line.partition(":")
        headers[key.lower()] = value.strip()

    raw_length = headers.get("content-length")
    if raw_length is None:
        sys.stderr.write("hermes-mcp: dropping frame with no Content-Length\n")
        sys.stderr.flush()
        return _SKIP
    try:
        length = int(raw_length.strip())
    except (TypeError, ValueError):
        sys.stderr.write(f"hermes-mcp: dropping frame with bad Content-Length: {raw_length!r}\n")
        sys.stderr.flush()
        return _SKIP
    if length <= 0:
        # Empty/keepalive frame: skip it, do NOT treat as end-of-stream.
        return _SKIP

    if not _fill_buffer(stream, buffer, length, _read_timeout()):
        sys.stderr.write("hermes-mcp: incomplete message body (timeout or EOF); stopping\n")
        sys.stderr.flush()
        return _EOF
    raw = bytes(buffer[:length])
    del buffer[:length]
    return _decode_json(raw)


def _encode_message(payload: dict[str, Any], framing: str) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framing == "newline":
        return raw + b"\n"
    return f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw


def write_message(payload: dict[str, Any]) -> None:
    sys.stdout.buffer.write(_encode_message(payload, _OUTPUT_FRAMING))
    sys.stdout.buffer.flush()


def handle_message(message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    msg_id = message.get("id")
    if method == "initialize":
        params = message.get("params") or {}
        protocol_version = str(params.get("protocolVersion") or "2024-11-05")
        return result(msg_id, {"protocolVersion": protocol_version, "serverInfo": {"name": "hermes", "version": __version__}, "capabilities": {"tools": {}}})
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return result(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params", {})
        try:
            payload = call_tool(params.get("name"), params.get("arguments") or {})
            return result(msg_id, {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]})
        except Exception as exc:
            return result(msg_id, {"content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}], "isError": True})
    if msg_id is None:
        return None
    return error(msg_id, -32601, f"unknown method: {method}")


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    root = resolve_root(os.environ.get("HERMES_ROOT"))
    store.init_root(root)
    policy = default_policy()
    if name == "hermes.health":
        return {"ok": True, "root": str(root), "version": __version__, "offline_default": policy.offline_default}
    if name == "hermes.policy_get":
        return {
            "offline_default": policy.offline_default,
            "manual_login_only": policy.manual_login_only,
            "allow_remote_fallbacks": policy.allow_remote_fallbacks,
            "rule": "queue URLs without fetching; no remote fallback",
        }
    if name == "hermes.project_create":
        row = store.create_project(root, args["slug"], args["title"])
        return {"id": row["id"], "slug": row["slug"], "title": row["title"]}
    if name == "hermes.source_add_file":
        row = store.add_file_source(root, args["project"], Path(args["path"]).expanduser(), args["kind"])
        return {"id": row["id"], "status": row["status"], "origin": row["origin"]}
    if name == "hermes.source_enqueue_url":
        assert_url_can_be_queued(args["url"])
        row = store.enqueue_url(root, args["project"], args["url"], args.get("reason", ""))
        return {"id": row["id"], "status": row["status"], "no_fetch": bool(row["no_fetch"])}
    if name == "hermes.ingest_source":
        return ingest_source(root, args["project"], int(args["source"]))
    if name == "hermes.search":
        try:
            limit = int(args.get("limit", 10))
        except (TypeError, ValueError):
            limit = 10
        rows = store.search(root, args["project"], args["query"], limit, raw=bool(args.get("raw")))
        return {"count": len(rows), "results": [dict(row) for row in rows]}
    if name == "hermes.export_bundle":
        path = export_project(root, args["project"], args.get("format", "bundle"))
        return {"output_path": str(path)}
    if name == "hermes.provider_health":
        return provider_health()
    if name == "hermes.provider_search_queue":
        try:
            max_results = int(args.get("max_results", 10))
        except (TypeError, ValueError):
            max_results = 10
        max_results = min(max(max_results, 1), 20)  # match CLI clamp; avoid 0/negative slice surprises
        results = search_local_searxng(args["query"], max_results, bool(args.get("allow_network")))
        queued = []
        for item in results:
            row = store.enqueue_url(root, args["project"], item.url, f"local-search-stack query: {args['query']}")
            queued.append({"source_id": row["id"], "title": item.title, "url": item.url, "engine": item.engine})
        return {"query": args["query"], "count": len(queued), "queued": queued}
    if name == "hermes.provider_capture_url":
        capture = capture_local_page(args["url"], bool(args.get("allow_network")))
        return store.add_captured_url_artifact(
            root,
            args["project"],
            args["url"],
            capture.markdown,
            title=capture.title,
            provider=capture.provider,
            html=capture.html,
            metadata={"status_code": capture.status_code},
        )
    raise KeyError(f"unknown tool: {name}")


def result(msg_id: Any, payload: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": payload}


def error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


if __name__ == "__main__":
    main()
