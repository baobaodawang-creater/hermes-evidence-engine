from __future__ import annotations

import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from hermes import cli, store
from hermes.intake import ingest_source


class DoctorOfflineTests(unittest.TestCase):
    def test_offline_overrides_providers_and_never_probes(self) -> None:
        # --offline must guarantee no route subprocess and no loopback connect,
        # even when --providers is also passed.
        boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network probe ran under --offline"))
        with tempfile.TemporaryDirectory() as tmp:
            captured: dict[str, object] = {}
            with (
                patch("hermes.cli.provider_health", side_effect=boom),
                patch("hermes.cli.render", side_effect=lambda args, payload: captured.update(payload) or 0),
            ):
                rc = cli.cmd_doctor(Namespace(root=tmp, json=True, offline=True, providers=True))
            self.assertEqual(rc, 0)
            self.assertEqual(captured["network_probe"], "disabled")
            self.assertTrue(captured["offline"])
            self.assertNotIn("route", captured)
            self.assertNotIn("providers", captured)

    def test_providers_without_offline_does_probe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            captured: dict[str, object] = {}
            with (
                patch(
                    "hermes.cli.provider_health",
                    return_value={
                        "route": {"ok": "true", "protected_route": "false"},
                        "local_proxy_loopback": False,
                        "searxng_loopback": False,
                        "crawl4ai_loopback": False,
                        "local_ready": False,
                        "upstream_verified": "not_probed",
                    },
                ),
                patch("hermes.cli.render", side_effect=lambda args, payload: captured.update(payload) or 0),
            ):
                cli.cmd_doctor(Namespace(root=tmp, json=True, offline=False, providers=True))
            self.assertEqual(captured["network_probe"], "enabled")
            self.assertIn("route", captured)
            self.assertIn("providers", captured)
            self.assertFalse(captured["ok"])
            self.assertFalse(captured["providers"]["local_ready"])


class CliSearchExitCodeTests(unittest.TestCase):
    def test_search_unknown_project_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store.init_root(root)
            # was: silent exit 0 with count 0; now: error exit like other commands.
            rc = cli.main(["--root", str(root), "--json", "search", "ghost-project", "anything"])
            self.assertEqual(rc, 2)

    def test_search_special_chars_exit_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store.init_root(root)
            store.create_project(root, "demo", "Demo")
            src = root / "d.md"
            src.write_text("# T\n\nNotes on C++ and evidence review.\n", encoding="utf-8")
            s = store.add_file_source(root, "demo", src, "md")
            ingest_source(root, "demo", int(s["id"]))
            self.assertEqual(cli.main(["--root", str(root), "--json", "search", "demo", "C++"]), 0)
            self.assertEqual(cli.main(["--root", str(root), "--json", "search", "demo", "what is this?"]), 0)


if __name__ == "__main__":
    unittest.main()
