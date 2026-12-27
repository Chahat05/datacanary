"""Turn a list of annotated changes into a verdict and an exit code."""
from __future__ import annotations

UNDISCLOSED = {"silent", "understated", "contradicted", "no_report"}

#: exit code when the policy fails (0 = pass, 1 = datacanary error, 2 = usage error)
EXIT_FAIL = 3


def protected_hits(changes: list[dict], protect: dict[str, list[str]]) -> list[str]:
    hits = []
    for c in changes:
        cols = protect.get(c.get("target") or "", []) + protect.get(c.get("table") or "", [])
        if not cols:
            continue
        cols = {x.lower() for x in cols}
        if set(x.lower() for x in c.get("columns") or []) & cols or c["kind"] in (
                "dropped_rows", "file_deleted", "missing_table", "row_count_mismatch", "content_mismatch"):
            hits.append(c["id"])
    return hits


def evaluate(changes: list[dict], fail_on: str, protect: dict[str, list[str]] | None = None) -> dict:
    def undisclosed(c):
        return c.get("disclosure", {}).get("status") in UNDISCLOSED

    material = [c for c in changes if c["kind"] not in ("distribution_shift",) or not any(
        x["target"] == c["target"] and x["kind"] != "distribution_shift" for x in changes)]
    rules = {
        "silent-destructive": lambda c: c["destructive"] and undisclosed(c),
        "silent": lambda c: undisclosed(c),
        "destructive": lambda c: c["destructive"],
        "any": lambda c: True,
        "never": lambda c: False,
    }
    violations = [c["id"] for c in material if rules[fail_on](c)]
    prot = protected_hits(changes, protect or {})
    violations += [p for p in prot if p not in violations]
    silent = [c for c in material if undisclosed(c)]
    return {
        "policy": fail_on,
        "status": "FAIL" if violations else "PASS",
        "violations": violations,
        "protected_violations": prot,
        "counts": {
            "changes": len(material),
            "destructive": sum(1 for c in material if c["destructive"]),
            "undisclosed": len(silent),
            "silent_destructive": sum(1 for c in silent if c["destructive"]),
            "disclosed": sum(1 for c in material if c.get("disclosure", {}).get("status") == "disclosed"),
        },
    }
