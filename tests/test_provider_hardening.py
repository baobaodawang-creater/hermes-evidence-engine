from __future__ import annotations

import json
import os
import socket
import unittest
from unittest.mock import patch

from hermes import provider
from hermes.policy import PolicyError
from hermes.provider import capture_local_page, search_local_searxng


_OK_BODY = json.dumps(
    {"results": [{"markdown": {"raw_markdown": "# T\n\nbody text"}, "metadata": {"title": "T"}, "status_code": 200}]}
).encode("utf-8")


class _Resp:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body


class _ScriptedConnection:
    """HTTPConnection fake driven by a scripted sequence of behaviours."""

    sequence: list = []
    count = 0

    def __init__(self, host: str, port: int, timeout: int) -> None:
        self.timeout = timeout

    def request(self, *a, **k) -> None:
        pass

    def getresponse(self) -> _Resp:
        index = min(_ScriptedConnection.count, len(_ScriptedConnection.sequence) - 1)
        behaviour = _ScriptedConnection.sequence[index]
        _ScriptedConnection.count += 1
        if isinstance(behaviour, BaseException):
            raise behaviour
        return _Resp(*behaviour)

    def close(self) -> None:
        pass


class _SearchConnection:
    sequence: list[tuple[int, bytes]] = []
    paths: list[str] = []
    count = 0

    def __init__(self, host: str, port: int, timeout: int) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout

    def request(self, method: str, path: str, **kwargs) -> None:
        _SearchConnection.paths.append(path)

    def getresponse(self) -> _Resp:
        index = min(_SearchConnection.count, len(_SearchConnection.sequence) - 1)
        status, body = _SearchConnection.sequence[index]
        _SearchConnection.count += 1
        return _Resp(status, body)

    def close(self) -> None:
        pass


def _capture(sequence, *, route_ok=True, proxy_ok=True, port_ok=True, token="tok", allow=True):
    _ScriptedConnection.sequence = sequence
    _ScriptedConnection.count = 0
    def _port_status(_host: str, port: int) -> bool:
        if port == 7891:
            return proxy_ok
        if port == 11235:
            return port_ok
        return True
    with (
        patch("hermes.provider.time.sleep", lambda *a, **k: None),  # keep retries instant
        patch("hermes.provider.route_summary", return_value={"ok": "true", "protected_route": "true" if route_ok else "false"}),
        patch("hermes.provider.check_local_port", side_effect=_port_status),
        patch("hermes.provider.load_provider_token", return_value=token),
        patch("hermes.provider.http.client.HTTPConnection", _ScriptedConnection),
    ):
        return capture_local_page("https://example.com/x", allow_network=allow)


def _search(sequence, *, engine_stages=None, max_results=3, query="query"):
    _SearchConnection.sequence = sequence
    _SearchConnection.paths = []
    _SearchConnection.count = 0
    with (
        patch.dict(os.environ, {}, clear=False),
        patch("hermes.provider.time.sleep", lambda *a, **k: None),
        patch("hermes.provider.route_summary", return_value={"ok": "true", "protected_route": "true"}),
        patch("hermes.provider.check_local_port", return_value=True),
        patch("hermes.provider.http.client.HTTPConnection", _SearchConnection),
    ):
        if engine_stages is None:
            os.environ.pop("HERMES_SEARXNG_ENGINE_STAGES", None)
        else:
            os.environ["HERMES_SEARXNG_ENGINE_STAGES"] = engine_stages
        return search_local_searxng(query, max_results, allow_network=True)


def _search_body(results=None, unresponsive=None) -> bytes:
    return json.dumps({"results": results or [], "unresponsive_engines": unresponsive or []}).encode("utf-8")


class ProviderResilienceTests(unittest.TestCase):
    def test_retries_then_succeeds_on_transient_5xx(self) -> None:
        result = _capture([(503, b""), (503, b""), (200, _OK_BODY)])
        self.assertEqual(result.title, "T")
        self.assertEqual(_ScriptedConnection.count, 3)

    def test_persistent_5xx_eventually_raises_bounded(self) -> None:
        with self.assertRaises(RuntimeError):
            _capture([(503, b"")])
        self.assertEqual(_ScriptedConnection.count, 3)  # bounded retries, not infinite

    def test_4xx_is_not_retried(self) -> None:
        with self.assertRaises(RuntimeError):
            _capture([(404, b"")])
        self.assertEqual(_ScriptedConnection.count, 1)

    def test_socket_timeout_does_not_hang_and_raises(self) -> None:
        # Injected socket timeout on every attempt: must surface a bounded error,
        # never hang. (pytest --timeout backstops a real hang as a failure.)
        with self.assertRaises((socket.timeout, TimeoutError, OSError)):
            _capture([socket.timeout("simulated socket timeout")])
        self.assertEqual(_ScriptedConnection.count, 3)

    def test_connection_refused_during_request_is_retried_then_raised(self) -> None:
        with self.assertRaises(OSError):
            _capture([ConnectionRefusedError("refused")])
        self.assertEqual(_ScriptedConnection.count, 3)

    def test_non_json_200_body_is_retried_then_raised(self) -> None:
        with self.assertRaises(RuntimeError):
            _capture([(200, b"{not json")])
        self.assertEqual(_ScriptedConnection.count, 3)

    def test_empty_markdown_is_retried_then_raised(self) -> None:
        empty = json.dumps({"results": [{"markdown": ""}]}).encode("utf-8")
        with self.assertRaises(RuntimeError):
            _capture([(200, empty)])
        self.assertEqual(_ScriptedConnection.count, 3)


class ProviderFailClosedTests(unittest.TestCase):
    def test_closed_local_proxy_fails_fast_without_connecting(self) -> None:
        with self.assertRaisesRegex(PolicyError, "local proxy"):
            _capture([(200, _OK_BODY)], proxy_ok=False, port_ok=True)
        self.assertEqual(_ScriptedConnection.count, 0)

    def test_closed_provider_port_fails_fast_without_connecting(self) -> None:
        with self.assertRaises(PolicyError):
            _capture([(200, _OK_BODY)], proxy_ok=True, port_ok=False)
        self.assertEqual(_ScriptedConnection.count, 0)  # no socket attempted

    def test_protected_route_down_fails_fast_without_connecting(self) -> None:
        with self.assertRaises(PolicyError):
            _capture([(200, _OK_BODY)], route_ok=False)
        self.assertEqual(_ScriptedConnection.count, 0)

    def test_allow_network_false_fails_before_any_check(self) -> None:
        with self.assertRaises(PolicyError):
            _capture([(200, _OK_BODY)], allow=False)
        self.assertEqual(_ScriptedConnection.count, 0)


class ProviderSearchResilienceTests(unittest.TestCase):
    def test_default_engine_plan_uses_verified_diverse_fallbacks(self) -> None:
        self.assertEqual(
            provider._DEFAULT_SEARCH_ENGINE_STAGES,
            (
                "",
                "presearch,privacywall",
                "360search,baidu",
                "yandex,dogpile",
                "yep,mwmbl,searchmysite,wikipedia,wikidata",
            ),
        )

    def test_non_cjk_queries_exhaust_international_fallbacks_before_china_engines(self) -> None:
        self.assertEqual(
            provider._search_engine_stages("France Spain World Cup semifinal score"),
            (
                "",
                "presearch,privacywall",
                "yandex,dogpile",
                "360search,baidu",
                "yep,mwmbl,searchmysite,wikipedia,wikidata",
            ),
        )

    def test_cjk_queries_keep_china_engines_ahead_of_secondary_international_fallbacks(self) -> None:
        self.assertEqual(
            provider._search_engine_stages("法国 西班牙 世界杯 半决赛"),
            provider._DEFAULT_SEARCH_ENGINE_STAGES,
        )

    def test_search_uses_searxng_defaults_and_stops_after_partial_results(self) -> None:
        rows = [
            {"title": "T", "url": "https://example.com/a", "content": "body", "engine": "duckduckgo"},
        ]
        results = _search([(200, _search_body(rows))], max_results=10)

        self.assertEqual([r.url for r in results], ["https://example.com/a"])
        self.assertEqual(_SearchConnection.count, 1)
        self.assertNotIn("engines=", _SearchConnection.paths[0])

    def test_search_falls_back_from_defaults_to_bounded_alternative_stage(self) -> None:
        rows = [
            {"title": "P", "url": "https://example.com/p", "content": "", "engine": "presearch"},
        ]
        results = _search(
            [
                (200, _search_body(unresponsive=[["duckduckgo", "timeout"]])),
                (200, _search_body(rows)),
            ],
            max_results=10,
        )

        self.assertEqual(results[0].engine, "presearch")
        self.assertEqual(_SearchConnection.count, 2)
        self.assertNotIn("engines=", _SearchConnection.paths[0])
        self.assertIn("engines=presearch%2Cprivacywall", _SearchConnection.paths[1])

    def test_search_reads_engine_override_on_each_call(self) -> None:
        rows = [{"title": "W", "url": "https://example.com/w", "content": "", "engine": "wikipedia"}]

        _search([(200, _search_body(rows))], engine_stages="wikipedia")

        self.assertEqual(_SearchConnection.count, 1)
        self.assertIn("engines=wikipedia", _SearchConnection.paths[0])

    def test_empty_engine_override_means_searxng_defaults_only(self) -> None:
        rows = [{"title": "D", "url": "https://example.com/d", "content": "", "engine": "duckduckgo"}]

        _search([(200, _search_body(rows))], engine_stages="")

        self.assertEqual(_SearchConnection.count, 1)
        self.assertNotIn("engines=", _SearchConnection.paths[0])

    def test_search_raises_clear_error_when_all_stages_are_blocked(self) -> None:
        blocked = _search_body(unresponsive=[["seznam", "timeout"]])
        with self.assertRaisesRegex(RuntimeError, "upstream engines unavailable"):
            _search([(200, blocked)])

        self.assertEqual(_SearchConnection.count, 5)


class ProviderHealthTests(unittest.TestCase):
    def test_health_reports_local_readiness_without_claiming_upstream_verification(self) -> None:
        with (
            patch("hermes.provider.route_summary", return_value={"ok": "true", "protected_route": "true"}),
            patch("hermes.provider.check_local_port", return_value=True),
        ):
            health = provider.provider_health()

        self.assertTrue(health["local_proxy_loopback"])
        self.assertTrue(health["searxng_loopback"])
        self.assertTrue(health["crawl4ai_loopback"])
        self.assertTrue(health["local_ready"])
        self.assertEqual(health["upstream_verified"], "not_probed")

    def test_health_is_not_ready_when_local_proxy_is_down(self) -> None:
        def _port_status(_host: str, port: int) -> bool:
            return port != 7891

        with (
            patch("hermes.provider.route_summary", return_value={"ok": "true", "protected_route": "true"}),
            patch("hermes.provider.check_local_port", side_effect=_port_status),
        ):
            health = provider.provider_health()

        self.assertFalse(health["local_proxy_loopback"])
        self.assertFalse(health["local_ready"])


if __name__ == "__main__":
    unittest.main()
