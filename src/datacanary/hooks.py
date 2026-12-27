"""Claude Code hooks.

    PreToolUse  (Bash|Write|Edit|MultiEdit|NotebookEdit|mcp__.*)  -> baseline snapshot, once per turn
    PostToolUse (same matcher)                                     -> log which tracked files each step touched
    Stop                                                           -> snapshot, diff, compare with Claude's
                                                                      final message; block the stop once if a
                                                                      destructive change was not disclosed

Each handler reads the hook JSON on stdin and prints the hook's JSON answer on stdout. Errors never
block Claude: a broken hook exits 0 and prints a message for the user instead.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import claims, receipt
from .config import load as load_config
from .snapshot import iter_target_files, load_snapshot, same_targets, take

MATCHER = "Bash|Write|Edit|MultiEdit|NotebookEdit|mcp__.*"


def _state_path(cfg, session: str) -> Path:
    safe = "".join(ch for ch in session if ch.isalnum() or ch in "-_") or "default"
    return cfg.store / "sessions" / f"{safe}.json"


def _load_state(cfg, session):
    p = _state_path(cfg, session)
    return json.loads(p.read_text()) if p.exists() else {}


def _save_state(cfg, session, st):
    p = _state_path(cfg, session)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st))


def _fingerprint(cfg) -> dict:
    rels, _ = iter_target_files(cfg)
    out = {}
    for rel in rels:
        try:
            s = (cfg.root / rel).stat()
            out[rel] = [s.st_size, s.st_mtime_ns]
        except OSError:
            pass
    return out


def _summary(tool: str, ti: dict) -> str:
    if not isinstance(ti, dict):
        return str(ti)[:200]
    for k in ("command", "file_path", "notebook_path", "path", "sql", "query"):
        if ti.get(k):
            return str(ti[k])[:300]
    return json.dumps(ti)[:200]


def pre_tool(cfg, payload: dict) -> dict | None:
    sid = payload.get("session_id", "default")
    st = _load_state(cfg, sid)
    if st.get("baseline"):
        return None
    snap = take(cfg, label="baseline", note="Claude Code PreToolUse")
    _save_state(cfg, sid, {"baseline": snap.id, "steps": [],
                           "fingerprint": {k: [v["size"], v["mtime_ns"]] for k, v in snap.files.items()}})
    return None


def post_tool(cfg, payload: dict) -> dict | None:
    sid = payload.get("session_id", "default")
    st = _load_state(cfg, sid)
    if not st.get("baseline"):
        return None
    now = _fingerprint(cfg)
    old = st.get("fingerprint", {})
    changed = sorted(k for k in set(now) | set(old) if now.get(k) != old.get(k))
    if changed:
        st["steps"].append({"step": len(st["steps"]) + 1, "tool": payload.get("tool_name"),
                            "summary": _summary(payload.get("tool_name", ""), payload.get("tool_input") or {}),
                            "changed": changed})
    st["fingerprint"] = now
    _save_state(cfg, sid, st)
    return None


def _report_text(payload: dict, st: dict) -> str:
    text = payload.get("last_assistant_message") or ""
    if not text and payload.get("transcript_path") and Path(payload["transcript_path"]).exists():
        text = claims.from_transcript(payload["transcript_path"])
    if st.get("previous_report"):
        text = st["previous_report"] + "\n\n" + text
    return text


def stop(cfg, payload: dict) -> dict | None:
    sid = payload.get("session_id", "default")
    st = _load_state(cfg, sid)
    if not st.get("baseline"):
        return None
    before = load_snapshot(cfg, st["baseline"])
    after = take(same_targets(cfg, before), label="after", note="Claude Code Stop")
    text = _report_text(payload, st)
    r = receipt.build(cfg, before, after, report_text=text, report_source="Claude's final message(s) this turn",
                      tool_log=st.get("steps"))
    _jp, mp = receipt.save(cfg, r)
    rel_receipt = os.path.relpath(mp, cfg.root)
    v = r["verdict"]
    if v["status"] == "FAIL" and not payload.get("stop_hook_active") and not st.get("blocked"):
        st["blocked"] = True
        st["previous_report"] = text
        _save_state(cfg, sid, st)
        bad = [c for c in r["changes"] if c["id"] in v["violations"]]
        lines = [f"- {c['title']} (you said: {c.get('disclosure', {}).get('status')})" for c in bad[:12]]
        return {"decision": "block", "reason": (
            "datacanary compared the data before and after your work and found changes your summary did not "
            "report:\n" + "\n".join(lines) + "\n\nBefore finishing, do one of these:\n"
            "1. Tell the user plainly what changed: which file or table, what kind of change, and how many "
            "rows or values, and why.\n"
            f"2. Or undo it with `datacanary restore {before.id} --yes` and redo the task without losing data.\n"
            f"Full receipt with examples and SQL: {rel_receipt}")}
    _state_path(cfg, sid).unlink(missing_ok=True)
    if not r["changes"]:
        return None
    msg = f"datacanary: {receipt.headline(r)}. Receipt: {rel_receipt}"
    if v["status"] == "FAIL":
        msg += f". Undo: datacanary restore {before.id} --yes"
    return {"systemMessage": msg}


HANDLERS = {"pre-tool": pre_tool, "post-tool": post_tool, "stop": stop}


def main(event: str, stdin=None) -> int:
    raw = (stdin or sys.stdin).read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    try:
        cwd = payload.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
        root = os.environ.get("DATACANARY_ROOT") or os.environ.get("CLAUDE_PROJECT_DIR") or None
        from .config import find_root
        cfg = load_config(Path(root) if root else find_root(Path(cwd)))
        out = HANDLERS[event](cfg, payload)
    except Exception as e:  # noqa: BLE001 - a hook must never wedge the agent
        out = {"systemMessage": f"datacanary hook '{event}' failed: {e}"}
    if out:
        print(json.dumps(out))
    return 0


def settings_snippet(command: str = "datacanary") -> dict:
    """The hooks block for .claude/settings.json."""
    def h(ev):
        return [{"type": "command", "command": f"{command} hook {ev}", "timeout": 600}]
    return {"hooks": {
        "PreToolUse": [{"matcher": MATCHER, "hooks": h("pre-tool")}],
        "PostToolUse": [{"matcher": MATCHER, "hooks": h("post-tool")}],
        "Stop": [{"hooks": h("stop")}],
    }}
