from __future__ import annotations

import unittest

from hermes.policy import (
    FORBIDDEN_REMOTE_MARKERS,
    PolicyError,
    assert_url_can_be_queued,
    classify_url,
)


class ForbiddenMarkerTests(unittest.TestCase):
    def test_every_forbidden_marker_is_blocked_from_queueing(self) -> None:
        # Build URLs from the real marker list at runtime so this test file
        # itself stays free of literal marker strings (keeps `policy scan` clean).
        for marker in FORBIDDEN_REMOTE_MARKERS:
            url = f"https://host.example/path/{marker}?q=x"
            with self.subTest(marker=marker):
                self.assertFalse(classify_url(url)["allowed"])
                with self.assertRaises(PolicyError):
                    assert_url_can_be_queued(url)

    def test_ordinary_public_url_still_allowed(self) -> None:
        assert_url_can_be_queued("https://example.com/thread/1")
        self.assertTrue(classify_url("https://example.com/thread/1")["allowed"])


if __name__ == "__main__":
    unittest.main()
