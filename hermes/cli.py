from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from hermes import __version__, store
from hermes.export import export_project
from hermes.intake import ingest_source
from hermes.policy import (
    assert_url_can_be_queued,
    default_policy,
    resolve_root,
    scan_forbidden_markers,
)
from hermes.provider import capture_local_page, provider_health, search_local_searxng


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hermes")
    parser.add_argument("--root", default=None, help="Hermes root directory; defaults to cwd or HERMES_ROOT.")
    parser.add_argument("--json", action="store_true", help="Render machine-readable JSON.")
    sub = parser.add_subparsers(required=True)

    p = sub.add_parser("init")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("doctor")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--providers", action="store_true")
    p.set_defaults(func=cmd_doctor)

    policy = sub.add_parser("policy")
    policy_sub = policy.add_subparsers(required=True)
    p = policy_sub.add_parser("show")
    p.set_defaults(func=cmd_policy_show)
    p = policy_sub.add_parser("scan")
    p.add_argument("path", nargs="?", default=".")
    p.set_defaults(func=cmd_policy_scan)

    project = sub.add_parser("project")
    project_sub = project.add_subparsers(required=True)
    p = project_sub.add_parser("create")
    p.add_argument("slug")
    p.add_argument("--title", required=True)
    p.set_defaults(func=cmd_project_create)

    source = sub.add_parser("source")
    source_sub = source.add_subparsers(required=True)
    p = source_sub.add_parser("add-file")
    p.add_argument("project")
    p.add_argument("--path", required=True)
    p.add_argument("--kind", required=True, choices=["html", "md", "txt", "pdf", "note"])
    p.set_defaults(func=cmd_source_add_file)
    p = source_sub.add_parser("enqueue-url")
    p.add_argument("project")
    p.add_argument("--url", required=True)
    p.add_argument("--reason", default="")
    p.add_argument("--no-fetch", action="store_true", default=True)
    p.set_defaults(func=cmd_source_enqueue_url)

    p = sub.add_parser("ingest")
    p.add_argument("project")
    p.add_argument("--source", required=True, type=int)
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("search")
    p.add_argument("project")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--raw", action="store_true", help="Pass the query straight to FTS5 (advanced syntax); default escapes it.")
    p.set_defaults(func=cmd_search)

    queue = sub.add_parser("queue")
    queue_sub = queue.add_subparsers(required=True)
    p = queue_sub.add_parser("list")
    p.add_argument("project")
    p.set_defaults(func=cmd_queue_list)

    p = sub.add_parser("export")
    p.add_argument("project")
    p.add_argument("--format", choices=["bundle", "markdown"], default="bundle")
    p.set_defaults(func=cmd_export)

    provider = sub.add_parser("provider")
    provider_sub = provider.add_subparsers(required=True)
    p = provider_sub.add_parser("enable")
    p.add_argument("name", choices=["local-search-stack"])
    p.set_defaults(func=cmd_provider_enable)
    p = provider_sub.add_parser("health")
    p.add_argument("name", choices=["local-search-stack"])
    p.set_defaults(func=cmd_provider_health)
    p = provider_sub.add_parser("search")
    p.add_argument("project")
    p.add_argument("--query", required=True)
    p.add_argument("--max-results", type=int, default=10)
    p.add_argument("--allow-network", action="store_true")
    p.set_defaults(func=cmd_provider_search)
    p = provider_sub.add_parser("capture")
    p.add_argument("project")
    p.add_argument("--url", required=True)
    p.add_argument("--allow-network", action="store_true")
    p.set_defaults(func=cmd_provider_capture)

    p = sub.add_parser("session")
    session_sub = p.add_subparsers(required=True)
    note = session_sub.add_parser("note")
    note.add_argument("project")
    note.add_argument("--site", required=True)
    note.add_argument("--mode", default="manual")
    note.add_argument("--status", required=True)
    note.add_argument("--notes", default="")
    note.set_defaults(func=cmd_session_note)

    return parser


def cmd_init(args) -> int:
    root = resolve_root(args.root)
    root.mkdir(parents=True, exist_ok=True)
    store.init_root(root)
    return render(args, {"ok": True, "root": str(root), "version": __version__})


def cmd_doctor(args) -> int:
    root = resolve_root(args.root)
    store.init_root(root)
    policy = default_policy()
    # --offline guarantees no probing at all: it overrides --providers so neither
    # the route subprocess nor any loopback connect runs.
    probe_providers = bool(args.providers) and not args.offline
    payload: dict[str, object] = {
        "ok": True,
        "root": str(root),
        "version": __version__,
        "offline": bool(args.offline),
        "offline_default": policy.offline_default,
        "manual_login_only": policy.manual_login_only,
        "remote_fallbacks": policy.allow_remote_fallbacks,
        "network_probe": "enabled" if probe_providers else "disabled",
    }
    if probe_providers:
        health = provider_health()
        payload["route"] = health["route"]
        payload["providers"] = health
        payload["ok"] = bool(health["local_ready"])
    elif args.providers and args.offline:
        payload["providers_note"] = "skipped: --offline overrides --providers (no route or loopback probing)"
    return render(args, payload)


def cmd_policy_show(args) -> int:
    policy = default_policy()
    return render(
        args,
        {
            "offline_default": policy.offline_default,
            "manual_login_only": policy.manual_login_only,
            "allow_remote_fallbacks": policy.allow_remote_fallbacks,
            "local_proxy_url": policy.flclash_proxy_url,
            "searxng_url": policy.searxng_url,
            "crawl4ai_url": policy.crawl4ai_url,
            "rule": "fail closed; queue URLs without fetching",
        },
    )


def cmd_policy_scan(args) -> int:
    findings = scan_forbidden_markers(Path(args.path).expanduser().resolve())
    return render(args, {"ok": not findings, "findings": findings})


def cmd_project_create(args) -> int:
    root = resolve_root(args.root)
    store.init_root(root)
    row = store.create_project(root, args.slug, args.title)
    return render(args, {"id": row["id"], "slug": row["slug"], "title": row["title"]})


def cmd_source_add_file(args) -> int:
    root = resolve_root(args.root)
    row = store.add_file_source(root, args.project, Path(args.path).expanduser(), args.kind)
    return render(args, {"id": row["id"], "status": row["status"], "kind": row["kind"], "origin": row["origin"]})


def cmd_source_enqueue_url(args) -> int:
    if not args.no_fetch:
        raise RuntimeError("Hermes requires --no-fetch for URL sources")
    assert_url_can_be_queued(args.url)
    root = resolve_root(args.root)
    row = store.enqueue_url(root, args.project, args.url, args.reason)
    return render(args, {"id": row["id"], "status": row["status"], "no_fetch": bool(row["no_fetch"]), "origin": row["origin"]})


def cmd_ingest(args) -> int:
    root = resolve_root(args.root)
    return render(args, ingest_source(root, args.project, args.source))


def cmd_search(args) -> int:
    root = resolve_root(args.root)
    rows = store.search(root, args.project, args.query, args.limit, raw=getattr(args, "raw", False))
    payload = [dict(row) for row in rows]
    return render(args, {"count": len(payload), "results": payload})


def cmd_queue_list(args) -> int:
    root = resolve_root(args.root)
    rows = store.list_queue(root, args.project)
    return render(args, {"count": len(rows), "sources": [dict(row) for row in rows]})


def cmd_export(args) -> int:
    root = resolve_root(args.root)
    path = export_project(root, args.project, args.format)
    return render(args, {"output_path": str(path)})


def cmd_provider_enable(args) -> int:
    if args.name != "local-search-stack":
        raise RuntimeError("only the bundled local search stack is allowed")
    return render(
        args,
        {
            "enabled": args.name,
            "note": "provider enable records intent only; doctor --providers performs local loopback checks",
        },
    )


def cmd_provider_health(args) -> int:
    if args.name != "local-search-stack":
        raise RuntimeError("only the bundled local search stack is allowed")
    return render(args, provider_health())


def cmd_provider_search(args) -> int:
    root = resolve_root(args.root)
    store.init_root(root)
    results = search_local_searxng(args.query, min(max(args.max_results, 1), 20), args.allow_network)
    queued = []
    for item in results:
        row = store.enqueue_url(root, args.project, item.url, f"local-search-stack query: {args.query}")
        queued.append({"source_id": row["id"], "title": item.title, "url": item.url, "engine": item.engine})
    return render(args, {"query": args.query, "queued": queued, "count": len(queued)})


def cmd_provider_capture(args) -> int:
    root = resolve_root(args.root)
    store.init_root(root)
    result = capture_local_page(args.url, args.allow_network)
    artifact = store.add_captured_url_artifact(
        root,
        args.project,
        args.url,
        result.markdown,
        title=result.title,
        provider=result.provider,
        html=result.html,
        metadata={"status_code": result.status_code},
    )
    return render(args, artifact)


def cmd_session_note(args) -> int:
    root = resolve_root(args.root)
    with store.managed_connection(root, init_schema=True) as conn:
        project = store.get_project(conn, args.project)
        conn.execute(
            """
            INSERT INTO manual_sessions(project_id, site, mode, status, confirmed_at, notes)
            VALUES(?, ?, ?, ?, ?, ?)
            """,
            (project["id"], args.site, args.mode, args.status, store.now(), args.notes),
        )
        store.add_event(conn, project["id"], "hermes", "manual_session_note", "manual_session", None, args.site)
        conn.commit()
    return render(args, {"ok": True, "site": args.site, "status": args.status})


def render(args, payload: object) -> int:
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(_plain(payload))
    return 0


def _plain(payload: object) -> str:
    if isinstance(payload, dict):
        return "\n".join(f"{key}: {value}" for key, value in payload.items())
    return str(payload)


if __name__ == "__main__":
    raise SystemExit(main())
