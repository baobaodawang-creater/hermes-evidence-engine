from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from hermes.policy import PolicyError, default_policy, local_endpoint


class EndpointConfigTests(unittest.TestCase):
    def test_defaults_are_stable(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            policy = default_policy()
        self.assertEqual(policy.flclash_proxy_url, "http://127.0.0.1:7891")
        self.assertEqual(policy.searxng_url, "http://127.0.0.1:8899")
        self.assertEqual(policy.crawl4ai_url, "http://127.0.0.1:11235")

    def test_environment_overrides_are_used(self) -> None:
        values = {
            "HERMES_PROXY_URL": "http://localhost:7999",
            "HERMES_SEARXNG_URL": "http://127.0.0.1:8999",
            "HERMES_CRAWL4AI_URL": "http://localhost:12235",
        }
        with patch.dict(os.environ, values, clear=True):
            policy = default_policy()
        self.assertEqual(policy.flclash_proxy_url, values["HERMES_PROXY_URL"])
        self.assertEqual(policy.searxng_url, values["HERMES_SEARXNG_URL"])
        self.assertEqual(policy.crawl4ai_url, values["HERMES_CRAWL4AI_URL"])

    def test_unsafe_endpoint_forms_are_rejected(self) -> None:
        unsafe = (
            "http://192.168.1.2:7891",
            "http://user:pass@127.0.0.1:7891",
            "http://127.0.0.1:7891/?token=x",
            "http://127.0.0.1:7891/#secret",
            "https://127.0.0.1:7891",
            "http://127.0.0.1",
        )
        for value in unsafe:
            with self.subTest(value=value), self.assertRaises(PolicyError):
                local_endpoint(value, "test provider")


if __name__ == "__main__":
    unittest.main()
