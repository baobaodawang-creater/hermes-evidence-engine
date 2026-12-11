from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urlparse

from hermes.policy import PolicyError, assert_url_can_be_queued, check_local_port, default_policy, local_endpoint, route_summary


_RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}
_DEFAULT_SEARCH_ENGINE_STAGES = (
    "",  # let the local SearXNG instance use its configured default engines first
    # Verified through the protected local proxy for both CJK and
    # English queries. Keep each stage small so one blocked engine does not fan
    # requests out across the entire SearXNG catalog.
    "presearch,privacywall",
    "360search,baidu",
    "yandex,dogpile",
    "yep,mwmbl,searchmysite,wikipedia,wikidata",
)

_LATIN_SEARCH_ENGINE_STAGES = (
    "",  # the default pool is still the best first choice when it is healthy
    "presearch,privacywall",
    # For non-CJK queries, exhaust the second international fallback before
    # accepting a China-only result set. This prevents a transient outage in
    # the first two pools from turning an English search into 360-only output.
    "yandex,dogpile",
    "360search,baidu",
    "yep,mwmbl,searchmysite,wikipedia,wikidata",
)


class _RetryableProviderError(RuntimeError):
    """Internal: a transient provider failure worth retrying (5xx / empty / non-JSON body)."""


def _with_retries(operation, *, attempts: int = 3, base_delay: float = 0.5):
    """Run a local-provider network call with bounded exponential backoff.

    Retries only transient failures (connection refused/reset mid-flight,
    timeouts, 5xx, empty/non-JSON body) so a cold-started engine or a brief
    Docker hiccup no longer fails the whole operation on the first try. Policy
    refusals and 4xx (auth/not-found) are surfaced immediately, never retried.
    """
    last_exc: BaseException | None = None
    for attempt in range(attempts):
        try:
            return operation()
        except PolicyError:
            raise  # a policy refusal is final, not a transient error
        except (
            _RetryableProviderError,
            ConnectionError,
            TimeoutError,
            socket.timeout,
            http.client.HTTPException,
            OSError,
        ) as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(base_delay * (2 ** attempt))
                continue
            break
    assert last_exc is not None
    raise last_exc


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    content: str
    engine: str


@dataclass(frozen=True)
class CaptureResult:
    url: str
    title: str
    markdown: str
    html: str
    status_code: int | None
    provider: str = "local-search-stack"


def provider_health() -> dict[str, object]:
    route = route_summary()
    policy = default_policy()
    proxy_host, proxy_port = _local_proxy_endpoint()
    searxng_host, searxng_port = local_endpoint(policy.searxng_url, "SearXNG")
    crawl4ai_host, crawl4ai_port = local_endpoint(policy.crawl4ai_url, "page capture provider")
    proxy_ready = check_local_port(proxy_host, proxy_port)
    searxng_ready = check_local_port(searxng_host, searxng_port)
    crawl4ai_ready = check_local_port(crawl4ai_host, crawl4ai_port)
    local_ready = (
        route.get("protected_route") == "true"
        and proxy_ready
        and searxng_ready
        and crawl4ai_ready
    )
    return {
        "route": route,
        "local_proxy_loopback": proxy_ready,
        "searxng_loopback": searxng_ready,
        "crawl4ai_loopback": crawl4ai_ready,
        "local_ready": local_ready,
        # A live provider search/capture is the only upstream proof. Health is
        # intentionally honest about not performing public network requests.
        "upstream_verified": "not_probed",
    }


def _local_proxy_endpoint() -> tuple[str, int]:
    return local_endpoint(default_policy().flclash_proxy_url, "local proxy")


def assert_provider_allowed(allow_network: bool) -> None:
    """Gate network access: explicit opt-in + protected route only.

    The protected-route check is the safety boundary that keeps the host's real IP
    from leaking; its judgment logic is intentionally unchanged. Per-provider
    loopback health is checked by each caller (search vs capture) so a down
    SearXNG no longer blocks an unrelated capture, and route_summary() runs once
    per call instead of three times.
    """
    if not allow_network:
        raise PolicyError("provider network access requires explicit --allow-network")
    route = route_summary()
    if route.get("protected_route") != "true":
        raise PolicyError(
            "protected route check failed; refusing provider access. "
            "The privacy tunnel/gateway looks down or routing changed -- reconnect it and retry. "
            "Hermes will not expose your real IP."
        )
    proxy_host, proxy_port = _local_proxy_endpoint()
    if not check_local_port(proxy_host, proxy_port):
        raise PolicyError(
            f"local proxy is not reachable on {proxy_host}:{proxy_port}; "
            "refusing provider access rather than falling back to direct egress"
        )


def search_local_searxng(query: str, max_results: int, allow_network: bool) -> list[SearchResult]:
    assert_provider_allowed(allow_network)
    policy = default_policy()
    searxng_host, searxng_port = local_endpoint(policy.searxng_url, "SearXNG")
    if not check_local_port(searxng_host, searxng_port):
        raise PolicyError(f"local SearXNG is not reachable on {searxng_host}:{searxng_port}")

    results: list[SearchResult] = []
    seen_urls: set[str] = set()
    unresponsive: list[tuple[str, str]] = []

    stages = _search_engine_stages(query)
    for engines in stages:
        payload = _search_searxng_payload(query, engines=engines, host=searxng_host, port=searxng_port)
        unresponsive.extend(_coerce_unresponsive(payload.get("unresponsive_engines")))
        for item in payload.get("results") or []:
            if len(results) >= max_results:
                break
            url = str(item.get("url") or "")
            if not url or url in seen_urls:
                continue
            try:
                assert_url_can_be_queued(url)
            except PolicyError:
                continue  # skip forbidden/private result URLs rather than aborting the whole search
            seen_urls.add(url)
            results.append(
                SearchResult(
                    title=str(item.get("title") or ""),
                    url=url,
                    content=str(item.get("content") or ""),
                    engine=str(item.get("engine") or item.get("engines") or "searxng"),
                )
            )
        # max_results is an upper bound, not a fill target. Once a stage gives
        # any usable candidates, avoid sending more requests to unrelated
        # engines merely to pad the result list.
        if results:
            break

    if not results and unresponsive:
        raise RuntimeError(
            "SearXNG returned no queueable results; upstream engines unavailable: "
            + _format_unresponsive(unresponsive)
        )
    return results


def _search_engine_stages(query: str = "") -> tuple[str, ...]:
    """Resolve the bounded SearXNG plan for each search call.

    Reading the override here (instead of at module import) keeps repeated
    in-process calls and tests from freezing a stale engine plan. A host-level
    environment change still requires restarting an already-running MCP child.

    Unset means the automatic bounded plan. An explicitly empty value means
    the SearXNG-configured default engines only. Semicolon-separated values are
    exact stages; ``default`` represents the unfiltered default stage.
    """
    raw = os.environ.get("HERMES_SEARXNG_ENGINE_STAGES")
    if raw is None:
        if _contains_cjk(query):
            return _DEFAULT_SEARCH_ENGINE_STAGES
        return _LATIN_SEARCH_ENGINE_STAGES
    if not raw.strip():
        return ("",)

    stages: list[str] = []
    for item in raw.split(";"):
        stage = item.strip()
        if not stage:
            continue
        if stage.casefold() == "default":
            stage = ""
        if stage not in stages:
            stages.append(stage)
    return tuple(stages) or ("",)


def _contains_cjk(value: str) -> bool:
    return any(
        "\u3400" <= char <= "\u4dbf"
        or "\u4e00" <= char <= "\u9fff"
        or "\uf900" <= char <= "\ufaff"
        or "\u3040" <= char <= "\u30ff"
        or "\uac00" <= char <= "\ud7af"
        for char in value
    )


def _search_searxng_payload(query: str, *, engines: str = "", host: str | None = None, port: int | None = None) -> dict:
    if host is None or port is None:
        host, port = local_endpoint(default_policy().searxng_url, "SearXNG")
    params = {"q": query, "format": "json", "safesearch": "0"}
    if engines:
        params["engines"] = engines
    path = f"/search?{urlencode(params)}"

    def _do() -> dict:
        conn = http.client.HTTPConnection(host, port, timeout=20)
        try:
            conn.request("GET", path, headers={"Accept": "application/json"})
            response = conn.getresponse()
            body = response.read()
            status = response.status
        finally:
            conn.close()
        if status in _RETRYABLE_HTTP_STATUS:
            raise _RetryableProviderError(f"SearXNG returned HTTP {status}")
        if status >= 400:
            raise RuntimeError(f"SearXNG returned HTTP {status}")
        try:
            return json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, ValueError) as exc:
            raise _RetryableProviderError(f"SearXNG returned a non-JSON body: {exc}")

    return _with_retries(_do)


def _coerce_unresponsive(raw: object) -> list[tuple[str, str]]:
    if not isinstance(raw, list):
        return []
    out: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            out.append((str(item[0]), str(item[1])))
        else:
            out.append((str(item), "unavailable"))
    return out


def _format_unresponsive(items: list[tuple[str, str]]) -> str:
    seen: set[tuple[str, str]] = set()
    parts: list[str] = []
    for engine, reason in items:
        key = (engine, reason)
        if key in seen:
            continue
        seen.add(key)
        parts.append(f"{engine}: {reason}")
    return "; ".join(parts[:8])


def capture_local_page(url: str, allow_network: bool, token: str | None = None) -> CaptureResult:
    assert_url_can_be_queued(url)
    assert_provider_allowed(allow_network)
    policy = default_policy()
    capture_host, capture_port = local_endpoint(policy.crawl4ai_url, "page capture provider")
    if not check_local_port(capture_host, capture_port):
        raise PolicyError(f"local page capture provider is not reachable on {capture_host}:{capture_port}")
    provider_token = token if token is not None else load_provider_token()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if provider_token:
        headers["Authorization"] = f"Bearer {provider_token}"
    payload = json.dumps({"urls": [url]}).encode("utf-8")

    def _do() -> tuple[dict, str]:
        conn = http.client.HTTPConnection(capture_host, capture_port, timeout=45)
        try:
            conn.request("POST", "/crawl", body=payload, headers=headers)
            response = conn.getresponse()
            body = response.read()
            status = response.status
        finally:
            conn.close()
        if status in {401, 403} and not provider_token:
            raise PolicyError("provider token is required; load it from local env or Keychain before capture")
        if status in _RETRYABLE_HTTP_STATUS:
            raise _RetryableProviderError(f"page capture provider returned HTTP {status}")
        if status >= 400:
            raise RuntimeError(f"page capture provider returned HTTP {status}")
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, ValueError) as exc:
            raise _RetryableProviderError(f"page capture provider returned a non-JSON body: {exc}")
        result = _first_capture_result(data)
        markdown = _extract_markdown(result)
        if not markdown.strip():
            raise _RetryableProviderError("page capture provider returned no markdown")
        return result, markdown

    result, markdown = _with_retries(_do)
    return CaptureResult(
        url=url,
        title=_extract_title(result, markdown),
        markdown=markdown,
        html=str(result.get("html") or ""),
        status_code=_coerce_status(result.get("status_code")),
    )


def load_provider_token() -> str:
    for name in ("HERMES_PROVIDER_TOKEN", "HERMES_PAGE_PROVIDER_TOKEN"):
        value = os.environ.get(name)
        if value:
            return value
    try:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", "hermes-page-provider-token", "-w"],
            check=False,
            text=True,
            capture_output=True,
            timeout=2,
        )
    except Exception:
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _extract_markdown(result: dict) -> str:
    value = result.get("markdown") or ""
    if isinstance(value, dict):
        return str(value.get("raw_markdown") or value.get("markdown") or value.get("fit_markdown") or "")
    return str(value)


def _first_capture_result(data: object) -> dict:
    if isinstance(data, list):
        return data[0] if data and isinstance(data[0], dict) else {}
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("result"), dict):
        return data["result"]
    results = data.get("results")
    if isinstance(results, list) and results and isinstance(results[0], dict):
        return results[0]
    if isinstance(results, dict):
        return results
    return data


def _extract_title(result: dict, markdown: str) -> str:
    metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
    title = str(metadata.get("title") or result.get("title") or "").strip()
    if title:
        return title[:120]
    for line in markdown.splitlines():
        stripped = line.strip().strip("#").strip()
        if stripped:
            return stripped[:120]
    return "captured page"


def _coerce_status(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
