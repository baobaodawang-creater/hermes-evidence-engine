from __future__ import annotations

import json
from pathlib import Path

from hermes import store


def export_project(root: Path, project_slug: str, fmt: str = "bundle") -> Path:
    dirs = store.project_dirs(root, project_slug)
    with store.managed_connection(root) as conn:
        project = store.get_project(conn, project_slug)
        sources = conn.execute("SELECT * FROM sources WHERE project_id = ? ORDER BY id", (project["id"],)).fetchall()
        artifacts = conn.execute(
            """
            SELECT a.*, s.origin, s.kind AS source_kind
            FROM artifacts a JOIN sources s ON s.id = a.source_id
            WHERE s.project_id = ?
            ORDER BY a.id
            """,
            (project["id"],),
        ).fetchall()
    if fmt == "markdown":
        output = dirs["exports"] / f"{project_slug}-export.md"
        output.write_text(_render_markdown(project, sources, artifacts), encoding="utf-8")
        return output
    output = dirs["exports"] / f"{project_slug}-manifest.json"
    payload = {
        "project": dict(project),
        "sources": [dict(row) for row in sources],
        "artifacts": [dict(row) for row in artifacts],
    }
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return output


def _render_markdown(project, sources, artifacts) -> str:
    lines = [f"# {project['title']}", "", f"- slug: `{project['slug']}`", f"- sources: {len(sources)}", f"- artifacts: {len(artifacts)}", ""]
    lines.append("## Sources")
    for row in sources:
        lines.append(f"- #{row['id']} `{row['kind']}` {row['status']}: {row['origin']}")
    lines.extend(["", "## Artifacts"])
    for row in artifacts:
        lines.append(f"- #{row['id']} source #{row['source_id']}: {row['normalized_path']}")
    return "\n".join(lines).strip() + "\n"
