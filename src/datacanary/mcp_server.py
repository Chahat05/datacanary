"""datacanary MCP server (stdio).

Tools: snapshot, diff, receipt, list_snapshots, restore (dry run unless confirm=true), query.

The project root comes from DATACANARY_ROOT, else the server's working directory. Works with any
MCP client (Claude Code, Codex CLI, Gemini CLI, Cursor...).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import duckdb

from . import receipt as rc
from . import restore as rs
from .config import load as load_config
from .snapshot import list_snapshots as _list, load_snapshot, same_targets, take

MAX_ROWS = 200


def _cfg(targets=None):
    root = os.environ.get("DATACANARY_ROOT")
    return load_config(Path(root) if root else None, targets=targets)


def _slim(r: dict, limit: int = 30) -> dict:
    keep = ("id", "target", "table", "kind", "title", "count", "destructive", "columns", "disclosure", "sql",
            "details")
    return {"receipt_id": r["id"], "verdict": r["verdict"], "headline": rc.headline(r),
            "before": r["before"], "after": r["after"],
            "changes": [{k: c.get(k) for k in keep} | {"sample": c["sample"][:3]} for c in r["changes"][:limit]],
            "more_changes": max(0, len(r["changes"]) - limit), "other_files": r["other_files"],
            "could_not_verify": r["could_not_verify"]}


def snapshot(targets: list[str] | None = None, label: str | None = None) -> dict:
    """Snapshot the tracked data (files, folders, SQLite/DuckDB files, Postgres URLs). Call this BEFORE
    changing any data. Returns the snapshot id to diff against later."""
    s = take(_cfg(targets), label=label or "mcp")
    return {"snapshot": s.id, "files": len(s.files), "db_tables": len(s.tables), "errors": s.manifest["errors"]}


def diff(before: str = "latest", after: str | None = None, report_text: str | None = None,
         fail_on: str | None = None) -> dict:
    """Compare a snapshot with the current data (or with another snapshot). Pass your own summary of
    what you did as report_text: every change you did not mention comes back as 'silent'."""
    cfg = _cfg()
    b = load_snapshot(cfg, before)
    cfg = same_targets(cfg, b)
    a = load_snapshot(cfg, after) if after else take(cfg, label="after")
    r = rc.build(cfg, b, a, report_text=report_text, report_source="report_text (MCP)" if report_text else None,
                 fail_on=fail_on)
    rc.save(cfg, r)
    return _slim(r)


def receipt(receipt_id: str = "latest", format: str = "markdown") -> dict | str:
    """Read a saved receipt (markdown or json)."""
    cfg = _cfg()
    d = cfg.store / "receipts"
    p = d / f"{receipt_id}.{'md' if format == 'markdown' else 'json'}"
    if not p.exists():
        raise ValueError(f"no receipt {receipt_id}")
    return p.read_text() if format == "markdown" else json.loads(p.read_text())


def list_snapshots() -> dict:
    """Snapshots in this project, oldest first."""
    return {"snapshots": [{"id": s.id, "created": s.manifest.get("created_iso"), "files": len(s.files),
                           "note": s.manifest.get("note")} for s in _list(_cfg())]}


def restore(snapshot: str, paths: list[str] | None = None, confirm: bool = False) -> dict:
    """Restore files from a snapshot. Without confirm=true this only returns the plan. A safety
    snapshot is taken before anything is overwritten."""
    cfg = _cfg()
    s = load_snapshot(cfg, snapshot)
    p = rs.plan(cfg, s, paths)
    if not confirm:
        return {"dry_run": True, **p}
    return rs.apply(cfg, s, p)


_READ = re.compile(r"^\s*(select|with|describe|summarize|show|from|pragma\s+table_info|explain)\b", re.I)


def query(sql: str, receipt_id: str = "latest") -> dict:
    """Run one read-only SQL query against the `before` and `after` tables of a receipt's diff
    (the same databases the receipt's SQL uses). Returns up to 200 rows."""
    if not _READ.match(sql) or ";" in sql.strip().rstrip(";"):
        raise ValueError("query accepts a single SELECT / WITH / DESCRIBE / SUMMARIZE statement")
    cfg = _cfg()
    r = json.loads((cfg.store / "receipts" / f"{receipt_id}.json").read_text())
    ddir = cfg.root / r["diff_dir"]
    con = duckdb.connect()
    con.execute(f"ATTACH '{ddir / 'before.duckdb'}' AS before (READ_ONLY)")
    con.execute(f"ATTACH '{ddir / 'after.duckdb'}' AS after (READ_ONLY)")
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    cur = con.execute(sql.strip().rstrip(";"))
    cols = [d[0] for d in cur.description]
    rows = cur.fetchmany(MAX_ROWS + 1)
    from .engine.workspace import jsonable
    return {"columns": cols, "rows": [[jsonable(v) for v in row] for row in rows[:MAX_ROWS]],
            "truncated": len(rows) > MAX_ROWS}


TOOLS = [snapshot, diff, receipt, list_snapshots, restore, query]


def build_server():
    try:  # mcp >= 2
        from mcp.server.mcpserver import MCPServer as Server
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server
    server = Server("datacanary", instructions=(
        "datacanary records what changes in the user's data. Call snapshot before you modify data, and diff "
        "(with report_text = your summary) when you are done. Tell the user about every change marked "
        "silent, understated or contradicted, with its count, or restore it."))
    for fn in TOOLS:
        server.tool()(fn)
    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
