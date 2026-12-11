from __future__ import annotations

import json
from pathlib import Path

from hermes import store
from hermes.normalize import normalize_file, sha256_file


def ingest_source(root: Path, project_slug: str, source_id: int) -> dict[str, object]:
    with store.managed_connection(root, init_schema=True) as conn:
        source = store.get_source(conn, project_slug, source_id)
        if source["kind"] == "url":
            raise RuntimeError("URL sources are queued only; no fetch is performed")
        metadata = json.loads(source["metadata_json"] or "{}")
        raw_path = Path(metadata.get("raw_path", ""))
        if not raw_path.exists():
            raise FileNotFoundError(raw_path)
        title, body = normalize_file(raw_path, source["kind"])
        dirs = store.project_dirs(root, project_slug)
        normalized_path = dirs["normalized"] / f"source_{source_id}.md"
        normalized_path.write_text(_render_normalized(title, source, body), encoding="utf-8")
        artifact = store.create_artifact(
            conn,
            project_slug,
            source,
            "normalized_markdown",
            raw_path,
            normalized_path,
            sha256_file(raw_path),
            title,
            body,
        )
        conn.commit()
        return {
            "artifact_id": artifact["id"],
            "source_id": source_id,
            "title": title,
            "raw_path": str(raw_path),
            "normalized_path": str(normalized_path),
        }


def _render_normalized(title: str, source, body: str) -> str:
    return "\n".join(
        [
            "---",
            f"title: {json.dumps(title, ensure_ascii=False)}",
            f"source_id: {source['id']}",
            f"source_kind: {json.dumps(source['kind'], ensure_ascii=False)}",
            f"origin: {json.dumps(source['origin'], ensure_ascii=False)}",
            "---",
            "",
            body.strip(),
            "",
        ]
    )
