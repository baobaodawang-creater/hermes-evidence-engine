from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hermes.policy import PolicyError, assert_url_can_be_queued, scan_forbidden_markers
from hermes.provider import assert_provider_allowed


class PolicyTests(unittest.TestCase):
    def test_private_urls_are_blocked(self) -> None:
        for url in [
            "http://localhost",
            "http://127.0.0.1:8000",
            "http://10.0.0.1",
            "http://172.16.0.1",
            "http://192.168.1.1",
            "http://169.254.169.254",
            f"http://{'.'.join(('198', '18', '0', '1'))}",
        ]:
            with self.subTest(url=url):
                with self.assertRaises(PolicyError):
                    assert_url_can_be_queued(url)

    def test_public_domain_can_be_queued_without_fetch(self) -> None:
        assert_url_can_be_queued("https://example.com/thread/1")

    def test_static_scan_finds_direct_remote_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.py"
            marker = "https://" + "r." + "jina.ai" + "/http://example.com"
            path.write_text(f'import urllib.request\nurllib.request.urlopen("{marker}")\n', encoding="utf-8")
            findings = scan_forbidden_markers(Path(tmp))
        self.assertGreaterEqual(len(findings), 1)

    def test_provider_requires_explicit_allow_network(self) -> None:
        with self.assertRaises(PolicyError):
            assert_provider_allowed(False)


if __name__ == "__main__":
    unittest.main()
