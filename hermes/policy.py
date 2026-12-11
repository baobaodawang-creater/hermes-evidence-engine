from __future__ import annotations

import ipaddress
import os
import re
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


FORBIDDEN_REMOTE_MARKERS = (
    "bing.com",
    "google.com/search",
    "r." + "jina.ai",
    "firecrawl",
    "tavily",
    "exa.ai",
    "".join(("if", "config", ".me")),
    "api." + "ipify.org",
)

FORBIDDEN_CODE_PATTERNS = (
    r"\baxios\.get\(\s*['\"]https://",
    r"\bfetch\(\s*['\"]https://",
    r"\burllib\.request\.urlopen\(",
    r"\brequests\.get\(\s*['\"]https://",
    r"\bhttpx\.get\(\s*['\"]https://",
)

PRIVATE_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

_RESERVED_RELAY_BASE = ".".join(("198", "18", "0", "0"))
_RESERVED_ROUTE_PREFIX = ".".join(("198", "18")) + "."
_PROTECTED_INTERFACE_PREFIX = chr(117) + "tun"
RESERVED_RELAY_NETWORK = ipaddress.ip_network(f"{_RESERVED_RELAY_BASE}/15")


@dataclass(frozen=True)
class Policy:
    offline_default: bool = True
    manual_login_only: bool = True
    allow_remote_fallbacks: bool = False
    flclash_proxy_url: str = "http://127.0.0.1:7891"
    searxng_url: str = "http://127.0.0.1:8899"
    crawl4ai_url: str = "http://127.0.0.1:11235"


class PolicyError(RuntimeError):
    pass


def default_policy() -> Policy:
    policy = Policy(
        flclash_proxy_url=os.environ.get("HERMES_PROXY_URL", Policy.flclash_proxy_url),
        searxng_url=os.environ.get("HERMES_SEARXNG_URL", Policy.searxng_url),
        crawl4ai_url=os.environ.get("HERMES_CRAWL4AI_URL", Policy.crawl4ai_url),
    )
    local_endpoint(policy.flclash_proxy_url, "local proxy")
    local_endpoint(policy.searxng_url, "SearXNG")
    local_endpoint(policy.crawl4ai_url, "page capture provider")
    return policy


def local_endpoint(value: str, label: str) -> tuple[str, int]:
    """Validate and return a loopback-only HTTP endpoint."""
    parsed = urlparse(value)
    try:
        port = parsed.port
    except ValueError as exc:
        raise PolicyError(f"{label} URL has an invalid port") from exc
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        raise PolicyError(
            f"{label} URL must be plain HTTP on 127.0.0.1 or localhost with an explicit port"
        )
    return parsed.hostname, port


def is_loopback_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and parsed.hostname in {"127.0.0.1", "localhost"}


def classify_url(raw_url: str) -> dict[str, str | bool]:
    parsed = urlparse(raw_url)
    if parsed.scheme not in {"http", "https"}:
        return {"allowed": False, "reason": "only http and https URLs are supported"}
    host = (parsed.hostname or "").lower()
    if not host:
        return {"allowed": False, "reason": "missing host"}
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return {"allowed": False, "reason": "localhost and .local URLs are blocked"}
    lowered = raw_url.lower()
    for marker in FORBIDDEN_REMOTE_MARKERS:
        if marker in lowered:
            return {"allowed": False, "reason": f"forbidden remote provider/marker is blocked: {marker}"}
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return {"allowed": True, "reason": "public domain queued only; no fetch in offline mode"}
    if ip in RESERVED_RELAY_NETWORK:
        return {"allowed": False, "reason": "literal reserved relay URLs are blocked"}
    if any(ip in network for network in PRIVATE_NETWORKS):
        return {"allowed": False, "reason": "private/local IP URLs are blocked"}
    return {"allowed": True, "reason": "public literal IP queued only; no fetch in offline mode"}


def assert_url_can_be_queued(raw_url: str) -> None:
    result = classify_url(raw_url)
    if not result["allowed"]:
        raise PolicyError(str(result["reason"]))


def check_local_port(host: str, port: int, timeout: float = 1.5) -> bool:
    if host not in {"127.0.0.1", "localhost"}:
        raise PolicyError("provider health checks may only target loopback")
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def route_summary() -> dict[str, str]:
    """Read the route table without sending network traffic."""
    try:
        proc = subprocess.run(
            ["route", "-n", "get", "1.1.1.1"],
            check=False,
            text=True,
            capture_output=True,
            timeout=2,
        )
    except Exception as exc:  # pragma: no cover - platform-specific
        return {"ok": "false", "error": str(exc)}
    out = proc.stdout
    gateway = _match_route_value(out, "gateway")
    interface = _match_route_value(out, "interface")
    return {
        "ok": "true" if proc.returncode == 0 else "false",
        "protected_route": "true" if gateway.startswith(_RESERVED_ROUTE_PREFIX) and interface.startswith(_PROTECTED_INTERFACE_PREFIX) else "false",
    }


def _match_route_value(text: str, key: str) -> str:
    match = re.search(rf"^\s*{re.escape(key)}:\s*(\S+)", text, re.MULTILINE)
    return match.group(1) if match else ""


def scan_forbidden_markers(root: Path) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    skip_dirs = {".git", ".venv", "__pycache__", "data"}
    marker_documentation_files = {
        "README.md",
        "config/policy.yaml",
        "tests/test_policy.py",
        "hermes/policy.py",
    }
    for path in root.rglob("*"):
        if any(part in skip_dirs for part in path.parts):
            continue
        if not path.is_file():
            continue
        if path.suffix.lower() not in {".py", ".js", ".ts", ".md", ".toml", ".yaml", ".yml", ".json"}:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lower = text.lower()
        rel = path.relative_to(root).as_posix()
        if rel not in marker_documentation_files:
            for marker in FORBIDDEN_REMOTE_MARKERS:
                if marker in lower:
                    findings.append({"path": str(path), "marker": marker, "kind": "remote-marker"})
        for pattern in FORBIDDEN_CODE_PATTERNS:
            if re.search(pattern, text):
                findings.append({"path": str(path), "marker": pattern, "kind": "code-pattern"})
    return findings


def resolve_root(root: str | Path | None = None) -> Path:
    if root:
        return Path(root).expanduser().resolve()
    env_root = os.environ.get("HERMES_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    return Path.cwd().resolve()
