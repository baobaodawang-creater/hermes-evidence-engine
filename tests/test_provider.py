from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from hermes.policy import PolicyError
from hermes.provider import capture_local_page


class _FakeResponse:
    status = 200

    def read(self) -> bytes:
        return json.dumps(
            {
                "results": [
                    {
                        "markdown": {"raw_markdown": "# Captured\n\nBody text."},
                        "metadata": {"title": "Captured"},
                        "status_code": 200,
                    }
                ]
            }
        ).encode("utf-8")


class _FakeConnection:
    instances: list["_FakeConnection"] = []

    def __init__(self, host: str, port: int, timeout: int) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.method = ""
        self.path = ""
        self.headers: dict[str, str] = {}
        _FakeConnection.instances.append(self)

    def request(self, method: str, path: str, body: bytes, headers: dict[str, str]) -> None:
        self.method = method
        self.path = path
        self.headers = headers

    def getresponse(self) -> _FakeResponse:
        return _FakeResponse()

    def close(self) -> None:
        pass


class ProviderTests(unittest.TestCase):
    def test_capture_requires_explicit_allow_network_before_connection(self) -> None:
        with patch("hermes.provider.http.client.HTTPConnection") as connection:
            with self.assertRaises(PolicyError):
                capture_local_page("https://example.com/thread/1", allow_network=False)
        connection.assert_not_called()

    def test_capture_uses_loopback_provider_and_extracts_markdown(self) -> None:
        _FakeConnection.instances = []
        with (
            patch("hermes.provider.route_summary", return_value={"ok": "true", "protected_route": "true"}),
            patch("hermes.provider.check_local_port", return_value=True),
            patch("hermes.provider.load_provider_token", return_value="local-token"),
            patch("hermes.provider.http.client.HTTPConnection", _FakeConnection),
        ):
            result = capture_local_page("https://example.com/thread/1", allow_network=True)

        self.assertEqual(result.title, "Captured")
        self.assertIn("Body text.", result.markdown)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(_FakeConnection.instances), 1)
        connection = _FakeConnection.instances[0]
        self.assertEqual(connection.host, "127.0.0.1")
        self.assertEqual(connection.port, 11235)
        self.assertEqual(connection.method, "POST")
        self.assertEqual(connection.path, "/crawl")
        self.assertEqual(connection.headers["Authorization"], "Bearer local-token")

    def test_capture_uses_configured_loopback_port(self) -> None:
        _FakeConnection.instances = []
        with (
            patch.dict(os.environ, {"HERMES_CRAWL4AI_URL": "http://localhost:12235"}),
            patch("hermes.provider.route_summary", return_value={"ok": "true", "protected_route": "true"}),
            patch("hermes.provider.check_local_port", return_value=True),
            patch("hermes.provider.load_provider_token", return_value="local-token"),
            patch("hermes.provider.http.client.HTTPConnection", _FakeConnection),
        ):
            capture_local_page("https://example.com/thread/1", allow_network=True)

        self.assertEqual(_FakeConnection.instances[0].host, "localhost")
        self.assertEqual(_FakeConnection.instances[0].port, 12235)


if __name__ == "__main__":
    unittest.main()
