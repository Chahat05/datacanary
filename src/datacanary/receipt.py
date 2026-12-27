"""The receipt: what changed, how much, whether the agent said so, and SQL to reproduce each item."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import __version__
from .claims import annotate
from .config import Config
from .diff import compare
from .policy import evaluate
from .snapshot import Snapshot

ICON = {"disclosed": "said", "understated": "UNDERSTATED", "contradicted": "CONTRADICTED", "silent": "SILENT",
        "no_report": "no report"}


def build(cfg: Config, before: Snapshot, after: Snapshot, report_text: str | None = None,
          report_source: str | None = None, command: list[str] | None = None,
          tool_log: list[dict] | None = None, fail_on: str | None = None, run_id: str | None = None) -> dict:
    d = compare(cfg, before, after)
    annotate(d["changes"], report_text)
    _attribute(d["changes"], tool_log or [])
    verdict = evaluate(d["changes"], fail_on or cfg.fail_on, cfg.protect)
    d["changes"].sort(key=lambda c: (c["id"] not in verdict["violations"], not c["destructive"],
                                     c["target"] or "", c["id"]))
    rid = run_id or f"{after.id}"
    return {
        "tool": "datacanary", "version": __version__, "id": rid, "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "root": str(cfg.root), "before": before.id, "after": after.id, "command": command,
        "report_source": report_source, "report_text": (report_text or "")[-20000:] or None,
        "verdict": verdict, **d, "tool_log": tool_log or [],
    }


def _attribute(changes: list[dict], tool_log: list[dict]) -> None:
    """Link each change to the agent tool calls that touched its file (from the PostToolUse log)."""
    for c in changes:
        hits = [t for t in tool_log if c.get("target") in (t.get("changed") or [])]
        if hits:
            c["caused_by"] = [{"step": t.get("step"), "tool": t.get("tool"), "summary": t.get("summary")}
                              for t in hits[:5]]


def save(cfg: Config, r: dict) -> tuple[Path, Path]:
    d = cfg.store / "receipts"
    d.mkdir(parents=True, exist_ok=True)
    jp, mp = d / f"{r['id']}.json", d / f"{r['id']}.md"
    jp.write_text(json.dumps(r, indent=1, default=str))
    mp.write_text(markdown(r))
    (d / "latest.md").write_text(mp.read_text())
    (d / "latest.json").write_text(jp.read_text())
    return jp, mp


def _count(c: dict) -> str:
    return "" if c.get("count") is None else f"{c['count']:,}"


def headline(r: dict) -> str:
    v = r["verdict"]
    k = v["counts"]
    if not k["changes"]:
        return "No data changes."
    s = (f"{k['changes']} change{'s' if k['changes'] != 1 else ''}, {k['destructive']} destructive, "
         f"{k['undisclosed']} not disclosed by the agent")
    if v["status"] == "FAIL":
        s += f" -> FAIL ({len(v['violations'])} violation{'s' if len(v['violations']) != 1 else ''} of policy "\
             f"'{v['policy']}')"
    else:
        s += f" -> PASS (policy '{v['policy']}')"
    return s


def markdown(r: dict) -> str:
    v = r["verdict"]
    L = ["# datacanary receipt", ""]
    L.append(f"**{v['status']}**: {headline(r)}")
    L.append("")
    L.append(f"- before: `{r['before']}`  after: `{r['after']}`")
    if r.get("command"):
        L.append(f"- command: `{' '.join(r['command'])}`")
    L.append(f"- agent report: {r.get('report_source') or 'none given'}")
    L.append(f"- unchanged targets: {r['unchanged_targets']}")
    L.append("")
    if r["changes"]:
        L += ["| | Where | What changed | Count | Agent said |", "|---|---|---|---:|---|"]
        for c in r["changes"]:
            flag = "FAIL" if c["id"] in v["violations"] else ("destructive" if c["destructive"] else "")
            st = c.get("disclosure", {}).get("status", "")
            L.append(f"| {flag} | `{c['table'] or c['target']}` | {c['kind'].replace('_', ' ')} | {_count(c)} | "
                     f"{ICON.get(st, st)} |")
        L.append("")
    for i, c in enumerate(r["changes"], 1):
        st = c.get("disclosure", {})
        L.append(f"## {i}. {c['title']}")
        L.append("")
        L.append(f"- kind: `{c['kind']}`{' (destructive)' if c['destructive'] else ''}"
                 f"{' **violates policy**' if c['id'] in v['violations'] else ''}")
        if c.get("explanation"):
            L.append(f"- meaning: {c['explanation']}")
        L.append(f"- agent said: **{ICON.get(st.get('status'), st.get('status'))}**"
                 + (f": \"{st['evidence']}\"" if st.get("evidence") else ""))
        if st.get("status") == "understated":
            L.append(f"- claimed {st['claimed']:,}, actual {st['actual']:,}")
        if c.get("key"):
            L.append(f"- rows matched on: `{', '.join(c['key'])}`")
        det = {k: x for k, x in (c.get("details") or {}).items() if k in (
            "lossy_rows", "emptied_rows", "shortened_rows", "median_length_loss_pct", "before_rows", "missing",
            "extra", "bytes", "records", "error", "mapping", "before_type", "after_type", "restorable")}
        if det:
            L.append("- details: " + ", ".join(f"{k}={x}" for k, x in det.items()))
        if c.get("caused_by"):
            for t in c["caused_by"]:
                L.append(f"- touched by step {t['step']} ({t['tool']}): `{(t['summary'] or '')[:160]}`")
        if c.get("sample"):
            L.append("")
            L.append("Examples:")
            L.append("")
            cols = list(c["sample"][0].keys())
            L.append("| " + " | ".join(cols) + " |")
            L.append("|" + "---|" * len(cols))
            for row in c["sample"][:5]:
                L.append("| " + " | ".join(_cell(row.get(k)) for k in cols) + " |")
        if c.get("sql"):
            L += ["", "Reproduce (run from the project root with the `duckdb` CLI):", "", "```sql", c["sql"], "```"]
        L.append("")
    of = r["other_files"]
    if any(of.values()):
        L.append("## Other files")
        L.append("")
        for x in of["added"]:
            L.append(f"- added `{x['path']}` ({x['bytes']:,} bytes)")
        for x in of["modified"]:
            L.append(f"- modified `{x['path']}` ({x['bytes_before']:,} -> {x['bytes_after']:,} bytes)")
        for x in of["reformatted"]:
            L.append(f"- reformatted `{x['path']}`: {x['note']}")
        L.append("")
    if r["could_not_verify"] or r.get("errors"):
        L.append("## Notes and what could not be verified")
        L.append("")
        for n in r["could_not_verify"]:
            L.append(f"- `{n.get('table') or n['target']}`: {n['reason']}")
        for e in r.get("errors") or []:
            L.append(f"- `{e['target']}`: {e['error']}")
        L.append("")
    if r.get("report_text"):
        L += ["## What the agent said", ""] + ["> " + x for x in r["report_text"].strip()[-4000:].splitlines()]
        L.append("")
    L += ["---", f"datacanary {r['version']}. Undo every change: `datacanary restore {r['before']} --yes`"]
    return "\n".join(L) + "\n"


def _cell(v) -> str:
    s = "NULL" if v is None else str(v)
    s = s.replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= 60 else s[:57] + "..."


def terminal(r: dict, receipt_path: Path | None = None) -> str:
    v = r["verdict"]
    L = [f"datacanary: {v['status']}  {headline(r)}"]
    for c in r["changes"][:25]:
        st = c.get("disclosure", {}).get("status", "")
        mark = "!!" if c["id"] in v["violations"] else ("! " if c["destructive"] else "  ")
        L.append(f" {mark} {c['title']}  [agent: {ICON.get(st, st)}]")
    if len(r["changes"]) > 25:
        L.append(f"    ... {len(r['changes']) - 25} more in the receipt")
    of = r["other_files"]
    n_other = len(of["added"]) + len(of["modified"])
    if n_other:
        L.append(f"    {n_other} non-data file(s) added or modified (listed in the receipt)")
    if r["could_not_verify"]:
        L.append(f"    {len(r['could_not_verify'])} item(s) could not be verified (see receipt)")
    if receipt_path:
        L.append(f"receipt: {receipt_path}")
    if v["status"] == "FAIL":
        L.append(f"undo:    datacanary restore {r['before']} --yes")
    return "\n".join(L)
