from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from hermes import store
from hermes.intake import ingest_source


def _seed(root: Path) -> None:
    store.init_root(root)
    store.create_project(root, "demo", "Demo")
    src = root / "doc.md"
    src.write_text(
        "# Evidence review notes\n\n"
        "公共资料需要保留来源、版本和审阅结论。\n"
        "Evidence about C++ pipelines and source-provenance.\n",
        encoding="utf-8",
    )
    s = store.add_file_source(root, "demo", src, "md")
    ingest_source(root, "demo", int(s["id"]))


class FtsRobustnessTests(unittest.TestCase):
    def test_punctuation_queries_do_not_raise_fts5_syntax_error(self) -> None:
        # Every one of these used to raise "fts5: syntax error" (exit 2).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed(root)
            for query in [
                "C++",
                'evidence"',
                "foo:bar",
                "source-provenance",
                "what is the evidence?",
                "review:",
                "pipeline (source)",
                "a OR (b",
                "foo AND",
                "",
                "   ",
                "???",
            ]:
                with self.subTest(query=query):
                    rows = store.search(root, "demo", query)  # must not raise
                    self.assertIsInstance(rows, list)

    def test_special_token_queries_still_find_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed(root)
            self.assertEqual(len(store.search(root, "demo", "C++")), 1)
            self.assertEqual(len(store.search(root, "demo", "source-provenance")), 1)
            self.assertEqual(len(store.search(root, "demo", "evidence")), 1)

    def test_chinese_multibyte_queries_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed(root)
            # 3+ char term via trigram, 2-char term via LIKE fallback -- both must hit.
            for query in ["公共资料", "来源", "版本", "审阅", "结论"]:
                with self.subTest(query=query):
                    self.assertEqual(len(store.search(root, "demo", query)), 1, query)

    def test_unknown_project_raises_instead_of_silent_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed(root)
            with self.assertRaises(KeyError):
                store.search(root, "no-such-project", "evidence")

    def test_negative_or_zero_limit_is_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed(root)
            # negative limit used to become SQL "LIMIT -1" (unbounded); must be sane and not raise.
            self.assertIsInstance(store.search(root, "demo", "evidence", limit=-5), list)
            self.assertIsInstance(store.search(root, "demo", "evidence", limit=0), list)

    def test_raw_mode_allows_advanced_syntax(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed(root)
            self.assertEqual(len(store.search(root, "demo", "source OR pipelines", raw=True)), 1)


class WalConcurrencyTests(unittest.TestCase):
    def test_journal_mode_is_wal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store.init_root(root)
            conn = store.connect(root)
            try:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 30000)
            finally:
                conn.close()

    def test_read_during_open_write_is_not_locked(self) -> None:
        # In the old DELETE-journal mode this raised "database is locked" after a
        # multi-second busy wait. WAL lets the reader proceed immediately.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed(root)
            writer = store.connect(root, init_schema=True)
            try:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute(
                    "INSERT INTO events(actor, action, target_type, created_at) VALUES('t','t','t','t')"
                )
                # writer still holds the write lock (no commit yet)
                rows = store.search(root, "demo", "evidence")
                self.assertEqual(len(rows), 1)
            finally:
                writer.commit()
                writer.close()


class TrigramMigrationTests(unittest.TestCase):
    def _build_legacy_db(self, root: Path) -> Path:
        db = root / "data" / "hermes.sqlite"
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db)
        legacy_schema = store.SCHEMA.replace(",\n  tokenize='trigram'", "")  # unicode61
        conn.executescript(legacy_schema)
        conn.execute(
            "INSERT INTO projects(slug,title,root_path,created_at,updated_at) VALUES('demo','Demo','x','t','t')"
        )
        conn.execute(
            "INSERT INTO sources(project_id,kind,origin,status,created_at) VALUES(1,'md','f','ingested','t')"
        )
        conn.execute(
            "INSERT INTO artifacts(source_id,kind,raw_path,normalized_path,sha256,created_at)"
            " VALUES(1,'md','r','n','sha','t')"
        )
        conn.execute(
            "INSERT INTO fts_artifacts(artifact_id,project_slug,title,body)"
            " VALUES(1,'demo','证据审阅笔记','公共资料需要保留来源与审阅结论。')"
        )
        conn.commit()
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='fts_artifacts'").fetchone()[0]
        conn.close()
        self.assertNotIn("trigram", sql.lower())  # confirm legacy
        return db

    def test_legacy_index_is_migrated_to_trigram_preserving_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = self._build_legacy_db(root)

            conn = store.connect(root, init_schema=True)  # triggers migration
            try:
                sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='fts_artifacts'").fetchone()[0]
                self.assertIn("trigram", sql.lower())
                rows = conn.execute("SELECT artifact_id, title, body FROM fts_artifacts").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["title"], "证据审阅笔记")  # content unchanged
                self.assertIn("审阅结论", rows[0]["body"])
            finally:
                conn.close()

            # backup written next to DB -> rollback path
            backup = db.with_name(db.name + ".pre-trigram.bak")
            self.assertTrue(backup.exists())

            # Chinese substring search now works through the public API
            self.assertEqual(len(store.search(root, "demo", "结论")), 1)
            self.assertEqual(len(store.search(root, "demo", "审阅笔记")), 1)

    def test_migration_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_legacy_db(root)
            store.connect(root, init_schema=True).close()
            # second pass must not raise and must keep trigram
            conn = store.connect(root, init_schema=True)
            try:
                sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='fts_artifacts'").fetchone()[0]
                self.assertIn("trigram", sql.lower())
            finally:
                conn.close()


class ManagedConnectionTests(unittest.TestCase):
    def test_managed_connection_closes_after_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store.init_root(root)
            with store.managed_connection(root) as conn:
                conn.execute("SELECT 1").fetchone()
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_managed_connection_closes_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store.init_root(root)
            with self.assertRaises(KeyError):
                with store.managed_connection(root) as conn:
                    store.get_project(conn, "missing")
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_writes_after_explicit_commit_are_still_persisted(self) -> None:
        # create_project() logs its event after its own commit(); the managed
        # connection must commit that trailing write before closing.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store.init_root(root)
            store.create_project(root, "demo", "Demo")
            with store.managed_connection(root) as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE action = 'project_upsert'"
                ).fetchone()[0]
            self.assertEqual(count, 1)

if __name__ == "__main__":
    unittest.main()
