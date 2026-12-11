from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hermes import store
from hermes.intake import ingest_source
from hermes.normalize import normalize_file


class StoreTests(unittest.TestCase):
    def test_file_ingest_and_search(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store.init_root(root)
            store.create_project(root, "demo", "Demo")
            source_file = root / "input.md"
            source_file.write_text("# Hermes\n\nHermes keeps evidence local.\n", encoding="utf-8")
            source = store.add_file_source(root, "demo", source_file, "md")
            artifact = ingest_source(root, "demo", int(source["id"]))
            self.assertTrue(Path(str(artifact["normalized_path"])).exists())
            rows = store.search(root, "demo", "evidence")
            self.assertEqual(len(rows), 1)

    def test_url_is_queued_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store.init_root(root)
            store.create_project(root, "demo", "Demo")
            source = store.enqueue_url(root, "demo", "https://example.com", "candidate")
            self.assertEqual(source["status"], "queued_no_fetch")
            self.assertEqual(source["no_fetch"], 1)

    def test_captured_url_artifact_is_indexed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store.init_root(root)
            store.create_project(root, "demo", "Demo")
            artifact = store.add_captured_url_artifact(
                root,
                "demo",
                "https://example.com/thread/1",
                "# Captured Thread\n\nForum body with edge evidence.",
                title="Captured Thread",
                metadata={"status_code": 200},
            )
            self.assertTrue(Path(str(artifact["raw_path"])).exists())
            self.assertTrue(Path(str(artifact["normalized_path"])).exists())
            rows = store.search(root, "demo", "edge")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["origin"], "https://example.com/thread/1")

    def test_markdown_frontmatter_is_not_used_as_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.md"
            path.write_text("---\ntitle: metadata\n---\n\n# Visible Title\n\nBody.\n", encoding="utf-8")
            title, _ = normalize_file(path, "md")
            self.assertEqual(title, "Visible Title")


if __name__ == "__main__":
    unittest.main()
