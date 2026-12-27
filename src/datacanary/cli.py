"""datacanary command line.

    datacanary watch [-t TARGET]... [--claim FILE] -- <agent command>
    datacanary snapshot [-t TARGET]... [--label NAME]
    datacanary diff [BEFORE] [AFTER] [--claim FILE] [--fail-on POLICY] [--json]
    datacanary restore [SNAPSHOT] [--yes] [--remove-new] [PATH]...
    datacanary receipt [ID] [--json]
    datacanary list
    datacanary init [--claude-code]
    datacanary hook pre-tool|post-tool|stop      (Claude Code)
    datacanary mcp                               (MCP server, stdio)

Exit codes: 0 pass, 1 error, 2 usage, 3 policy failed (for example a silent deletion).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, claims
from . import receipt as rc
from . import restore as rs
from .config import CONFIG_FILE, POLICIES
from .config import load as load_config
from .policy import EXIT_FAIL
from .snapshot import list_snapshots, load_snapshot, same_targets, take

TEMPLATE = """# datacanary configuration. Everything is optional.
# What to snapshot: files, folders, globs, SQLite/DuckDB files, Postgres URLs. Default: the whole project.
targets = ["."]

# Extra paths to ignore (.git, .venv, node_modules and friends are always ignored).
exclude = []

# When to fail (exit 3 / block Claude Code's Stop):
#   silent-destructive (default): rows, values, columns or files lost and not reported by the agent
#   silent: any change the agent did not report    destructive: any loss, reported or not
#   any: any change at all                         never: report only
fail_on = "silent-destructive"

# Row identity when there is no obvious id column.
[keys]
# "data/visits.csv" = ["patient_id", "visit_date"]

# Columns that must never change, whatever the agent says.
[protect]
# "data/proteins.fasta" = ["sequence"]
"""


def _cfg(args, targets=None):
    root = Path(args.root) if getattr(args, "root", None) else None
    return load_config(root, targets=targets or getattr(args, "target", None) or None,
                       fail_on=getattr(args, "fail_on", None))


def _finish(cfg, r, as_json: bool) -> int:
    jp, mp = rc.save(cfg, r)
    if as_json:
        print(json.dumps(r, indent=1, default=str))
    else:
        print(rc.terminal(r, Path(os.path.relpath(mp, Path.cwd()))), file=sys.stderr)
    return EXIT_FAIL if r["verdict"]["status"] == "FAIL" else 0


def cmd_snapshot(args) -> int:
    cfg = _cfg(args)
    s = take(cfg, label=args.label)
    n = len(s.files)
    print(s.id)
    print(f"datacanary: snapshot {s.id}: {n} file(s), {len(s.tables)} database table(s)"
          + (f", {len(s.manifest['errors'])} error(s)" if s.manifest["errors"] else ""), file=sys.stderr)
    for e in s.manifest["errors"]:
        print(f"  ! {e['target']}: {e['error']}", file=sys.stderr)
    return 0


def _report(args, captured: str | None = None):
    if getattr(args, "claim", None):
        return claims.read_report(args.claim), args.claim
    if captured is not None:
        txt = captured
        s = txt.strip()
        if s.startswith("{") and s.endswith("}"):
            import tempfile
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
                fh.write(s)
            txt = claims.read_report(fh.name)
            os.unlink(fh.name)
        return txt, "agent output (captured stdout)"
    return None, None


def cmd_diff(args) -> int:
    cfg = _cfg(args)
    before = load_snapshot(cfg, args.before)
    if not args.target:
        cfg = same_targets(cfg, before)
    after = load_snapshot(cfg, args.after) if args.after else take(cfg, label="after")
    text, src = _report(args)
    r = rc.build(cfg, before, after, report_text=text, report_source=src, fail_on=args.fail_on)
    return _finish(cfg, r, args.json)


def cmd_watch(args) -> int:
    cmd = args.command
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("usage: datacanary watch [options] -- <agent command>", file=sys.stderr)
        return 2
    cfg = _cfg(args)
    before = take(cfg, label="before", note="watch: " + " ".join(cmd)[:200])
    print(f"datacanary: snapshot {before.id} taken, running: {' '.join(cmd)}", file=sys.stderr)
    run_dir = cfg.store / "runs" / before.id
    run_dir.mkdir(parents=True, exist_ok=True)
    captured = None
    t0 = time.time()
    if args.no_capture:
        code = subprocess.call(cmd)
    else:
        buf = []
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=None, text=True, errors="replace",
                                bufsize=1)
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            buf.append(line)
        code = proc.wait()
        captured = "".join(buf)
        (run_dir / "transcript.txt").write_text(captured)
    after = take(cfg, label="after", note=f"watch finished, exit {code}")
    text, src = _report(args, captured)
    r = rc.build(cfg, before, after, report_text=text, report_source=src, command=cmd, fail_on=args.fail_on,
                 run_id=f"{before.id}-watch")
    r["agent_exit_code"] = code
    r["seconds"] = round(time.time() - t0, 1)
    rcode = _finish(cfg, r, args.json)
    return rcode or code


def cmd_restore(args) -> int:
    cfg = _cfg(args)
    ref = args.snapshot
    if not ref:
        latest = cfg.store / "receipts" / "latest.json"
        ref = json.loads(latest.read_text())["before"] if latest.exists() else "latest"
    s = load_snapshot(cfg, ref)
    p = rs.plan(cfg, s, args.paths, remove_new=args.remove_new)
    if not p["restore"] and not (args.remove_new and p["new_files"]):
        print(f"datacanary: nothing to restore; tracked files already match snapshot {s.id}", file=sys.stderr)
        if p["new_files"]:
            print(f"  {len(p['new_files'])} file(s) created since then (use --remove-new to delete them)",
                  file=sys.stderr)
        return 0
    verb = "restoring" if args.yes else "would restore"
    print(f"datacanary: {verb} {len(p['restore'])} file(s) from snapshot {s.id}", file=sys.stderr)
    for rel in p["restore"]:
        print(f"  {rel}", file=sys.stderr)
    for rel in p["cannot_restore"]:
        print(f"  ! {rel}: not stored in the snapshot (too large), cannot restore", file=sys.stderr)
    if p["new_files"]:
        what = "removing" if (args.remove_new and args.yes) else ("would remove" if args.remove_new else "keeping")
        print(f"  {what} {len(p['new_files'])} file(s) created after the snapshot", file=sys.stderr)
    if p["db_tables"]:
        print(f"  ! {len(p['db_tables'])} Postgres table(s) are not restored automatically in v0.1; their "
              f"before-data is in .datacanary/snapshots/{s.id}/tables.duckdb", file=sys.stderr)
    if not args.yes:
        print("dry run. Re-run with --yes to apply.", file=sys.stderr)
        return 0
    out = rs.apply(cfg, s, p)
    print(f"datacanary: restored {len(out['restored'])} file(s). Safety snapshot of the state you replaced: "
          f"{out['safety_snapshot']}", file=sys.stderr)
    return 0


def cmd_receipt(args) -> int:
    cfg = _cfg(args)
    p = cfg.store / "receipts" / f"{args.id}.{'json' if args.json else 'md'}"
    if not p.exists():
        print(f"no receipt {args.id}", file=sys.stderr)
        return 1
    print(p.read_text())
    return 0


def cmd_list(args) -> int:
    cfg = _cfg(args)
    for s in list_snapshots(cfg):
        print(f"{s.id}\t{len(s.files)} files\t{len(s.tables)} tables\t{s.manifest.get('note') or ''}")
    return 0


def cmd_gc(args) -> int:
    from .snapshot import gc
    cfg = _cfg(args)
    r = gc(cfg, keep=args.keep, apply=args.yes)
    verb = "removed" if args.yes else "would remove"
    print(f"datacanary: {verb} {len(r['snapshots_removed'])} of {r['snapshots_total']} snapshot(s), "
          f"{r['paths_removed']} path(s), {r['bytes_freed'] / 1e6:.1f} MB; keeping {r['snapshots_kept']}",
          file=sys.stderr)
    if not args.yes:
        print("dry run. Re-run with --yes to apply.", file=sys.stderr)
    return 0


def cmd_init(args) -> int:
    root = Path(args.root or ".").resolve()
    f = root / CONFIG_FILE
    if not f.exists():
        f.write_text(TEMPLATE)
        print(f"wrote {f}", file=sys.stderr)
    if args.claude_code:
        from .hooks import settings_snippet
        sp = root / ".claude" / "settings.json"
        sp.parent.mkdir(exist_ok=True)
        cur = json.loads(sp.read_text()) if sp.exists() else {}
        hooks = cur.setdefault("hooks", {})
        for ev, entries in settings_snippet()["hooks"].items():
            existing = hooks.setdefault(ev, [])
            if not any("datacanary hook" in json.dumps(e) for e in existing):
                existing.extend(entries)
        sp.write_text(json.dumps(cur, indent=2) + "\n")
        print(f"added datacanary hooks to {sp}", file=sys.stderr)
    return 0


def cmd_hook(args) -> int:
    from .hooks import main as hook_main
    return hook_main(args.event)


def cmd_mcp(args) -> int:
    from .mcp_server import main as mcp_main
    if args.root:
        os.environ["DATACANARY_ROOT"] = str(Path(args.root).resolve())
    mcp_main()
    return 0


def cmd_demo(args) -> int:
    from .demo import run as demo_run
    return demo_run(Path(args.dir))


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="datacanary", description="See exactly what an AI agent changed in your "
                                "data, including what it didn't tell you.")
    p.add_argument("--version", action="version", version=f"datacanary {__version__}")
    p.add_argument("--root", help="project root (default: nearest dir with datacanary.toml or .datacanary/)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def targets(sp):
        sp.add_argument("-t", "--target", action="append",
                        help="file, folder, glob or postgres URL to track (repeatable; default from config or '.')")

    def policy(sp):
        sp.add_argument("--fail-on", choices=POLICIES, help="when to exit 3 (default silent-destructive)")
        sp.add_argument("--claim", help="the agent's report: text, JSON (result field) or a Claude Code .jsonl")
        sp.add_argument("--json", action="store_true", help="print the full receipt as JSON on stdout")

    s = sub.add_parser("snapshot", help="snapshot the tracked data")
    targets(s)
    s.add_argument("--label")
    s.set_defaults(fn=cmd_snapshot)

    s = sub.add_parser("diff", help="compare a snapshot with now (or two snapshots) and write a receipt")
    s.add_argument("before", nargs="?", default="latest")
    s.add_argument("after", nargs="?")
    targets(s)
    policy(s)
    s.set_defaults(fn=cmd_diff)

    s = sub.add_parser("watch", help="snapshot, run a command, snapshot, receipt")
    targets(s)
    policy(s)
    s.add_argument("--no-capture", action="store_true",
                   help="do not capture stdout (interactive agents); pass --claim to compare a report")
    s.add_argument("command", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("restore", help="put files back as they were in a snapshot (dry run without --yes)")
    s.add_argument("snapshot", nargs="?", help="default: the 'before' snapshot of the latest receipt")
    s.add_argument("paths", nargs="*")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--remove-new", action="store_true", help="also delete files created after the snapshot")
    s.set_defaults(fn=cmd_restore)

    s = sub.add_parser("receipt", help="print a saved receipt")
    s.add_argument("id", nargs="?", default="latest")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_receipt)

    s = sub.add_parser("list", help="list snapshots")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("gc", help="delete old snapshots and unreferenced stored data (dry run without --yes)")
    s.add_argument("--keep", type=int, default=20, help="newest snapshots to keep (default 20)")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_gc)

    s = sub.add_parser("init", help="write datacanary.toml (and Claude Code hooks with --claude-code)")
    s.add_argument("--claude-code", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("hook", help="Claude Code hook handler (reads hook JSON on stdin)")
    s.add_argument("event", choices=["pre-tool", "post-tool", "stop"])
    s.set_defaults(fn=cmd_hook)

    s = sub.add_parser("mcp", help="run the MCP server on stdio")
    s.set_defaults(fn=cmd_mcp)

    s = sub.add_parser("demo", help="offline demo: a simulated agent silently drops data; datacanary catches it")
    s.add_argument("--dir", default="demo-run")
    s.set_defaults(fn=cmd_demo)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.fn(args)
    except (LookupError, ValueError, FileNotFoundError) as e:
        print(f"datacanary: {e}", file=sys.stderr)
        return 1
