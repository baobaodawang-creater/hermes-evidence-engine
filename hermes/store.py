from __future__ import annotations

import json
import re
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from hermes.normalize import sha256_file


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  root_path TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  origin TEXT NOT NULL,
  status TEXT NOT NULL,
  no_fetch INTEGER NOT NULL DEFAULT 1,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  raw_path TEXT NOT NULL,
  normalized_path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  type TEXT NOT NULL,
  status TEXT NOT NULL,
  input_json TEXT NOT NULL DEFAULT '{}',
  result_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target_type TEXT NOT NULL,
  target_id INTEGER,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS manual_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  site TEXT NOT NULL,
  mode TEXT NOT NULL,
  status TEXT NOT NULL,
  confirmed_at TEXT,
  notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS review_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  artifact_id INTEGER NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
  verdict TEXT NOT NULL,
  note TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS fts_artifacts USING fts5(
  artifact_id UNINDEXED,
  project_slug UNINDEXED,
  title,
  body,
  tokenize='trigram'
);
"""

# Standalone DDL used when migrating an existing unicode61 index to trigram.
_FTS_TRIGRAM_DDL = """
CREATE VIRTUAL TABLE fts_artifacts USING fts5(
  artifact_id UNINDEXED,
  project_slug UNINDEXED,
  title,
  body,
  tokenize='trigram'
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(root: Path, *, init_schema: bool = False) -> sqlite3.Connection:
    """Open a connection to the Hermes index.

    Concurrency hardening: WAL mode lets readers and writers proceed without
    blocking each other (the old DELETE-journal mode froze every command for
    up to busy_timeout whenever a write was in flight, then raised
    "database is locked"). A long, explicit busy_timeout waits out brief write
    locks instead of failing fast.

    Schema (DDL) is only run on write/init paths (``init_schema=True``). Read
    paths skip it so a plain ``search``/``queue list`` never has to take a write
    lock just to connect.
    """
    db_path = root / "data" / "hermes.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    if init_schema:
        conn.executescript(SCHEMA)
        conn.commit()
        _migrate_fts_to_trigram(conn, db_path)
    return conn


def _migrate_fts_to_trigram(conn: sqlite3.Connection, db_path: Path) -> bool:
    """One-time, in-place re-index of fts_artifacts to the trigram tokenizer.

    The default unicode61 tokenizer treats a run of CJK characters as a single
    token, so multi-character Chinese queries silently returned nothing. The
    trigram tokenizer fixes substring search for both Chinese and English.

    This only re-indexes existing text; it never changes the stored artifact
    body/title content. A consistent backup is written next to the DB before the
    destructive rebuild so the change can be rolled back.
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='fts_artifacts'"
    ).fetchone()
    if row is None:
        return False  # fresh DB: SCHEMA already created the trigram table
    if "trigram" in (row[0] or "").lower():
        return False  # already migrated
    backup_path = db_path.with_name(db_path.name + ".pre-trigram.bak")
    if not backup_path.exists():
        dest = sqlite3.connect(backup_path)
        try:
            conn.backup(dest)
        finally:
            dest.close()
    old_rows = conn.execute(
        "SELECT artifact_id, project_slug, title, body FROM fts_artifacts"
    ).fetchall()
    conn.execute("DROP TABLE fts_artifacts")
    conn.executescript(_FTS_TRIGRAM_DDL)
    conn.executemany(
        "INSERT INTO fts_artifacts(artifact_id, project_slug, title, body) VALUES(?, ?, ?, ?)",
        [tuple(r) for r in old_rows],
    )
    conn.commit()
    return True


def init_root(root: Path) -> None:
    (root / "data" / "projects").mkdir(parents=True, exist_ok=True)
    connect(root, init_schema=True).close()


@contextmanager
def managed_connection(root: Path, *, init_schema: bool = False):
    """Open a connection, commit (or roll back on error), then always close it.

    Same transaction semantics as ``with sqlite3.connect(...) as conn``, which
    commits on exit but leaves the connection open; this also closes it.
    """
    conn = connect(root, init_schema=init_schema)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def project_dirs(root: Path, slug: str) -> dict[str, Path]:
    base = root / "data" / "projects" / slug
    paths = {
        "base": base,
        "raw": base / "raw",
        "normalized": base / "normalized",
        "exports": base / "exports",
        "logs": base / "logs",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    return paths


def create_project(root: Path, slug: str, title: str) -> sqlite3.Row:
    timestamp = now()
    project_dirs(root, slug)
    with managed_connection(root, init_schema=True) as conn:
        conn.execute(
            """
            INSERT INTO projects(slug, title, root_path, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET title=excluded.title, updated_at=excluded.updated_at
            """,
            (slug, title, str(root), timestamp, timestamp),
        )
        conn.commit()
        row = get_project(conn, slug)
        add_event(conn, row["id"], "hermes", "project_upsert", "project", row["id"], title)
        return row


def get_project(conn: sqlite3.Connection, slug: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise KeyError(f"unknown project: {slug}")
    return row


def add_event(
    conn: sqlite3.Connection,
    project_id: int | None,
    actor: str,
    action: str,
    target_type: str,
    target_id: int | None,
    note: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO events(project_id, actor, action, target_type, target_id, note, created_at)
        VALUES(?, ?, ?, ?, ?, ?, ?)
        """,
        (project_id, actor, action, target_type, target_id, note, now()),
    )


def add_file_source(root: Path, project_slug: str, source_path: Path, kind: str) -> sqlite3.Row:
    if not source_path.exists() or not source_path.is_file():
        raise FileNotFoundError(source_path)
    dirs = project_dirs(root, project_slug)
    with managed_connection(root, init_schema=True) as conn:
        project = get_project(conn, project_slug)
        raw_name = f"pending_{source_path.name}"
        raw_path = _dedupe_path(dirs["raw"] / raw_name)
        shutil.copy2(source_path, raw_path)
        metadata = {"raw_path": str(raw_path), "original_path": str(source_path.resolve())}
        cur = conn.execute(
            """
            INSERT INTO sources(project_id, kind, origin, status, no_fetch, metadata_json, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (project["id"], kind, str(source_path.resolve()), "pending_ingest", 1, json.dumps(metadata), now()),
        )
        source_id = int(cur.lastrowid)
        final_raw = raw_path.with_name(f"source_{source_id}_{source_path.name}")
        raw_path.rename(final_raw)
        metadata["raw_path"] = str(final_raw)
        conn.execute("UPDATE sources SET metadata_json = ? WHERE id = ?", (json.dumps(metadata), source_id))
        add_event(conn, project["id"], "hermes", "source_add_file", "source", source_id, str(source_path))
        conn.commit()
        return conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()


def enqueue_url(root: Path, project_slug: str, url: str, reason: str) -> sqlite3.Row:
    with managed_connection(root, init_schema=True) as conn:
        project = get_project(conn, project_slug)
        metadata = {"reason": reason}
        cur = conn.execute(
            """
            INSERT INTO sources(project_id, kind, origin, status, no_fetch, metadata_json, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (project["id"], "url", url, "queued_no_fetch", 1, json.dumps(metadata), now()),
        )
        source_id = int(cur.lastrowid)
        add_event(conn, project["id"], "hermes", "source_enqueue_url", "source", source_id, reason)
        conn.commit()
        return conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()


def get_source(conn: sqlite3.Connection, project_slug: str, source_id: int) -> sqlite3.Row:
    project = get_project(conn, project_slug)
    row = conn.execute(
        "SELECT * FROM sources WHERE id = ? AND project_id = ?",
        (source_id, project["id"]),
    ).fetchone()
    if row is None:
        raise KeyError(f"unknown source for {project_slug}: {source_id}")
    return row


def create_artifact(
    conn: sqlite3.Connection,
    project_slug: str,
    source: sqlite3.Row,
    kind: str,
    raw_path: Path,
    normalized_path: Path,
    sha256: str,
    title: str,
    body: str,
) -> sqlite3.Row:
    cur = conn.execute(
        """
        INSERT INTO artifacts(source_id, kind, raw_path, normalized_path, sha256, created_at)
        VALUES(?, ?, ?, ?, ?, ?)
        """,
        (source["id"], kind, str(raw_path), str(normalized_path), sha256, now()),
    )
    artifact_id = int(cur.lastrowid)
    conn.execute(
        "INSERT INTO fts_artifacts(artifact_id, project_slug, title, body) VALUES(?, ?, ?, ?)",
        (artifact_id, project_slug, title, body),
    )
    conn.execute("UPDATE sources SET status = ? WHERE id = ?", ("ingested", source["id"]))
    add_event(conn, source["project_id"], "hermes", "ingest_source", "artifact", artifact_id, title)
    return conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()


def add_captured_url_artifact(
    root: Path,
    project_slug: str,
    url: str,
    markdown: str,
    *,
    title: str = "",
    provider: str = "local-search-stack",
    html: str = "",
    metadata: dict | None = None,
) -> dict[str, object]:
    dirs = project_dirs(root, project_slug)
    timestamp = now()
    metadata = dict(metadata or {})
    with managed_connection(root, init_schema=True) as conn:
        project = get_project(conn, project_slug)
        cur = conn.execute(
            """
            INSERT INTO sources(project_id, kind, origin, status, no_fetch, metadata_json, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                project["id"],
                "url",
                url,
                "captured_pending_ingest",
                0,
                json.dumps({"provider": provider, **metadata}),
                timestamp,
            ),
        )
        source_id = int(cur.lastrowid)
        raw_path = dirs["raw"] / f"source_{source_id}_capture.md"
        normalized_path = dirs["normalized"] / f"source_{source_id}.md"
        log_path = dirs["logs"] / f"source_{source_id}_capture.json"
        raw_path.write_text(markdown.strip() + "\n", encoding="utf-8")
        if html:
            html_path = dirs["logs"] / f"source_{source_id}_capture.html"
            html_path.write_text(html, encoding="utf-8")
            metadata["html_path"] = str(html_path)
        metadata.update({"raw_path": str(raw_path), "captured_at": timestamp, "provider": provider})
        log_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        conn.execute("UPDATE sources SET metadata_json = ? WHERE id = ?", (json.dumps(metadata), source_id))
        source = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        resolved_title = title.strip() or _title_from_markdown(markdown) or url
        normalized_path.write_text(_render_url_artifact(resolved_title, source, markdown), encoding="utf-8")
        artifact = create_artifact(
            conn,
            project_slug,
            source,
            "captured_markdown",
            raw_path,
            normalized_path,
            sha256_file(raw_path),
            resolved_title,
            markdown,
        )
        add_event(conn, project["id"], "hermes", "capture_url", "artifact", artifact["id"], url)
        conn.commit()
        return {
            "source_id": source_id,
            "artifact_id": artifact["id"],
            "title": resolved_title,
            "raw_path": str(raw_path),
            "normalized_path": str(normalized_path),
            "log_path": str(log_path),
        }


_FTS_SEARCH_SQL = """
    SELECT f.artifact_id, f.title,
           snippet(fts_artifacts, 3, '[', ']', '...', 12) AS snippet,
           a.normalized_path, a.raw_path, s.origin, s.kind AS source_kind
    FROM fts_artifacts f
    JOIN artifacts a ON a.id = f.artifact_id
    JOIN sources s ON s.id = a.source_id
    WHERE f.project_slug = ? AND fts_artifacts MATCH ?
    LIMIT ?
"""


def _query_tokens(query: str) -> list[str]:
    """Split a free-text query into word tokens (CJK runs stay together)."""
    return re.findall(r"\w+", query, flags=re.UNICODE)


def _fts_match_expr(tokens: list[str]) -> str:
    """Build a safe FTS5 MATCH expression from plain tokens.

    Every token is wrapped as a quoted string literal (inner ``"`` doubled), so
    user input containing ``- : + ( ) " ? * AND OR NEAR`` can never be parsed as
    FTS5 operators / column filters. Tokens are ANDed together.
    """
    return " ".join('"' + token.replace('"', '""') + '"' for token in tokens)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _make_snippet(body: str, tokens: list[str]) -> str:
    if not body:
        return ""
    lowered = body.lower()
    pos = -1
    for token in tokens:
        found = lowered.find(token.lower())
        if found != -1:
            pos = found
            break
    if pos == -1:
        return body[:120].strip()
    start = max(0, pos - 30)
    end = min(len(body), pos + 90)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(body) else ""
    return prefix + body[start:end].strip() + suffix


def _like_fallback(
    conn: sqlite3.Connection, project_slug: str, tokens: list[str], limit: int
) -> list[dict[str, object]]:
    """Recall path for tokens too short for the trigram index (e.g. 2-char CJK).

    Trigram cannot match query terms shorter than 3 characters, so a multi-char
    Chinese word like 来源 yields nothing from MATCH. This does a substring
    (LIKE) scan over the indexed title/body to recover those hits.
    """
    clauses = []
    params: list[object] = [project_slug]
    for token in tokens:
        pattern = f"%{_escape_like(token)}%"
        clauses.append("(f.title LIKE ? ESCAPE '\\' OR f.body LIKE ? ESCAPE '\\')")
        params.extend([pattern, pattern])
    sql = f"""
        SELECT f.artifact_id, f.title, f.body,
               a.normalized_path, a.raw_path, s.origin, s.kind AS source_kind
        FROM fts_artifacts f
        JOIN artifacts a ON a.id = f.artifact_id
        JOIN sources s ON s.id = a.source_id
        WHERE f.project_slug = ? AND {" AND ".join(clauses)}
        ORDER BY f.artifact_id
        LIMIT ?
    """
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    results = []
    for row in rows:
        record = dict(row)
        body = str(record.pop("body", "") or "")
        record["snippet"] = _make_snippet(body, tokens)
        results.append(record)
    return results


def search(
    root: Path, project_slug: str, query: str, limit: int = 10, *, raw: bool = False
) -> list[dict[str, object]]:
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 10
    if limit < 1:
        limit = 10
    with managed_connection(root) as conn:
        get_project(conn, project_slug)  # raise KeyError for unknown project (do not silently return [])
        if raw:
            rows = conn.execute(_FTS_SEARCH_SQL, (project_slug, query, limit)).fetchall()
            return [dict(row) for row in rows]
        tokens = _query_tokens(query)
        if not tokens:
            return []
        rows = conn.execute(_FTS_SEARCH_SQL, (project_slug, _fts_match_expr(tokens), limit)).fetchall()
        results = [dict(row) for row in rows]
        if not results:
            results = _like_fallback(conn, project_slug, tokens, limit)
        return results


def list_queue(root: Path, project_slug: str) -> list[sqlite3.Row]:
    with managed_connection(root) as conn:
        project = get_project(conn, project_slug)
        return conn.execute(
            """
            SELECT * FROM sources
            WHERE project_id = ? AND status IN ('queued_no_fetch', 'pending_ingest')
            ORDER BY id
            """,
            (project["id"],),
        ).fetchall()


def _dedupe_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    index = 2
    while True:
        candidate = parent / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _title_from_markdown(markdown: str) -> str:
    for line in markdown.splitlines():
        stripped = line.strip().strip("#").strip()
        if stripped:
            return stripped[:120]
    return ""


def _render_url_artifact(title: str, source: sqlite3.Row, markdown: str) -> str:
    return "\n".join(
        [
            "---",
            f"title: {json.dumps(title, ensure_ascii=False)}",
            f"source_id: {source['id']}",
            f"source_kind: {json.dumps(source['kind'], ensure_ascii=False)}",
            f"origin: {json.dumps(source['origin'], ensure_ascii=False)}",
            "---",
            "",
            markdown.strip(),
            "",
        ]
    )
