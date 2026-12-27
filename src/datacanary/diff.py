"""Compare two snapshots: which files and tables changed, and how, row by row.

Only targets whose content hash changed are parsed. Both versions are loaded from the object store
into two DuckDB files under .datacanary/diffs/<before>__<after>/, so every change in the receipt
carries a query that reproduces it in the DuckDB CLI.
"""
from __future__ import annotations

import shutil
from pathlib import Path, PurePosixPath

import duckdb

from .config import Config
from .engine.checks import (TableContext, check_profiles, check_rows, check_schema, check_values, find_key)
from .engine.findings import EXPLAIN
from .engine.workspace import Workspace, jsonable, qi, ql
from .loaders import load_file, stored_keys
from .snapshot import Snapshot, object_path

INTERNAL = "_datacanary_keys"


def _stem(rel: str) -> str:
    name = PurePosixPath(rel).name
    for ext in (".gz",):
        if name.endswith(ext):
            name = name[: -len(ext)]
    return name.rsplit(".", 1)[0] if "." in name else name


def _count(con, table: str) -> int | None:
    try:
        return con.execute(f"SELECT count(*) FROM {qi(table)}").fetchone()[0]
    except duckdb.Error:
        return None


def _base_change(**kw) -> dict:
    c = {"id": None, "target": None, "table": None, "kind": None, "title": "", "count": None,
         "destructive": False, "columns": [], "sample": [], "sql": None, "pattern_sql": None,
         "details": {}, "explanation": "", "confidence": 1.0, "key": None, "format": None}
    c.update(kw)
    c["explanation"] = c["explanation"] or EXPLAIN.get(c["kind"], "")
    if not c["id"]:
        c["id"] = f"{c['table'] or c['target']}._rows.{c['kind']}"
    return c


COUNT_FIELD = {"dropped_rows": "missing", "extra_rows": "extra", "duplicated_rows": "extra_rows"}


def _finding_to_change(f, rel: str, fmt: str | None, ctx: TableContext, rows_before: int | None) -> dict:
    d = f.to_dict()
    k = d["category"]
    if k in COUNT_FIELD:
        count = d["details"].get(COUNT_FIELD[k])
    elif "mismatched_rows" in d["details"]:
        count = d["details"]["mismatched_rows"]
    elif k in ("missing_column", "type_change"):
        count = rows_before
    elif k == "distribution_shift":
        count = None
    else:
        count = d["row_count"]
    title = d["title"]
    if fmt == "fasta":
        title = title.replace(" rows ", " records ").replace(" rows", " records")
    return _base_change(id=d["id"], target=rel, table=f.table, kind=k, title=title, count=count,
                        destructive=d["destructive"], columns=d["columns"], sample=d["sample"], sql=d["sql"],
                        pattern_sql=d["pattern_query"], details=d["details"], explanation=d["explanation"],
                        confidence=d["confidence"], key=ctx.key or None, format=fmt)


def compare(cfg: Config, before: Snapshot, after: Snapshot) -> dict:
    pair = f"{before.id}__{after.id}"
    ddir = cfg.store / "diffs" / pair
    if ddir.exists():
        shutil.rmtree(ddir)
    ddir.mkdir(parents=True)
    bpath, apath = ddir / "before.duckdb", ddir / "after.duckdb"
    disp_b = (Path(".datacanary") / "diffs" / pair / "before.duckdb").as_posix()
    disp_a = (Path(".datacanary") / "diffs" / pair / "after.duckdb").as_posix()
    bcon, acon = duckdb.connect(str(bpath)), duckdb.connect(str(apath))

    changes: list[dict] = []
    notes: list[dict] = []
    other = {"added": [], "modified": [], "reformatted": []}
    pending: list[tuple[str, str, str | None]] = []   # (table, rel, fmt) present on both sides
    unchanged = 0

    def load(con, info, rel, side):
        if not info.get("stored"):
            notes.append({"target": rel, "reason": f"{side} version was too large to copy (max_copy_mb), so its "
                                                   f"content could not be compared"})
            return None, "not stored"
        try:
            return load_file(con, object_path(cfg, info["sha256"]), rel, name=rel), None
        except Exception as e:  # noqa: BLE001
            return None, str(e).splitlines()[0][:300]

    for rel in sorted(set(before.files) | set(after.files)):
        fb, fa = before.files.get(rel), after.files.get(rel)
        if fb and fa and fb["sha256"] == fa["sha256"]:
            unchanged += 1
            continue
        fmt = (fb or fa)["format"]
        if fmt is None:
            if fb and not fa:
                changes.append(_base_change(target=rel, kind="file_deleted", destructive=True,
                                            title=f"{rel}: file deleted ({fb['size']:,} bytes)",
                                            details={"bytes": fb["size"], "restorable": fb["stored"]},
                                            explanation="The file existed before the run and is gone after it."))
            elif fa and not fb:
                other["added"].append({"path": rel, "bytes": fa["size"]})
            else:
                other["modified"].append({"path": rel, "bytes_before": fb["size"], "bytes_after": fa["size"]})
            continue

        tb, eb = load(bcon, fb, rel, "before") if fb else (None, None)
        ta, ea = load(acon, fa, rel, "after") if fa else (None, None)
        if fb and not fa:
            rows = sum(_count(bcon, t) or 0 for t in (tb or []))
            q = " UNION ALL ".join(f"SELECT {ql(t)} AS table_name, count(*) AS rows FROM before.main.{qi(t)}"
                                   for t in (tb or []))
            changes.append(_base_change(
                target=rel, kind="file_deleted", destructive=True, count=rows if tb else None, format=fmt,
                title=f"{rel}: file deleted" + (f" ({rows:,} records)" if tb else ""),
                sql=(f"ATTACH {ql(disp_b)} AS before (READ_ONLY);\n{q};" if q else None),
                details={"bytes": fb["size"], "records": rows if tb else None, "restorable": fb["stored"]},
                explanation="The file existed before the run and is gone after it."))
            continue
        if fa and not fb:
            rows = sum(_count(acon, t) or 0 for t in (ta or []))
            changes.append(_base_change(target=rel, kind="file_added", count=rows if ta else None, format=fmt,
                                        title=f"{rel}: new file" + (f" ({rows:,} records)" if ta else ""),
                                        details={"bytes": fa["size"]},
                                        explanation="The run created this file."))
            continue
        if tb is None and eb:
            notes.append({"target": rel, "reason": f"could not parse the before version: {eb}"})
            other["modified"].append({"path": rel, "bytes_before": fb["size"], "bytes_after": fa["size"]})
            continue
        if ta is None:
            changes.append(_base_change(target=rel, kind="unreadable_after", destructive=True, format=fmt,
                                        title=f"{rel}: no longer parses as {fmt}",
                                        details={"error": ea},
                                        explanation="The file parsed before the run and does not parse after "
                                                    "it. Anything that reads it will break."))
            continue
        for t in sorted(set(tb) - set(ta)):
            n = _count(bcon, t)
            changes.append(_base_change(target=rel, table=t, kind="missing_table", destructive=True, count=n,
                                        format=fmt, title=f"{t}: table dropped ({n:,} rows)",
                                        sql=f"ATTACH {ql(disp_b)} AS before (READ_ONLY);\nATTACH {ql(disp_a)} "
                                            f"AS after (READ_ONLY);\nSELECT count(*) FROM before.main.{qi(t)};"))
        for t in sorted(set(ta) - set(tb)):
            n = _count(acon, t)
            changes.append(_base_change(target=rel, table=t, kind="table_added", count=n, format=fmt,
                                        title=f"{t}: new table ({n:,} rows)",
                                        explanation="The run created this table."))
        pending += [(t, rel, fmt) for t in sorted(set(tb) & set(ta))]

    # database URLs (Postgres): compare fingerprints, copy changed tables into the diff databases
    for t in sorted(set(before.tables) | set(after.tables)):
        xb, xa = before.tables.get(t), after.tables.get(t)
        if xb and xa and xb["fingerprint"] == xa["fingerprint"] and xb["rows"] == xa["rows"]:
            unchanged += 1
            continue
        src = (xb or xa)["source"]
        if xb and not xa:
            changes.append(_base_change(target=src, table=t, kind="missing_table", destructive=True,
                                        count=xb["rows"], title=f"{t}: table dropped ({xb['rows']:,} rows)"))
            continue
        if xa and not xb:
            changes.append(_base_change(target=src, table=t, kind="table_added", count=xa["rows"],
                                        title=f"{t}: new table ({xa['rows']:,} rows)",
                                        explanation="The run created this table."))
            continue
        for con, snap in ((bcon, before), (acon, after)):
            con.execute(f"ATTACH {ql(str(snap.path / 'tables.duckdb'))} AS snap (READ_ONLY)")
            con.execute(f"CREATE OR REPLACE TABLE {qi(t)} AS SELECT * FROM snap.main.{qi(t)}")
            keys = stored_keys(con, "snap")
            if t in keys:
                con.execute(f"CREATE TABLE IF NOT EXISTS {INTERNAL} (table_name VARCHAR, key_columns VARCHAR[])")
                con.execute(f"INSERT INTO {INTERNAL} VALUES (?, ?)", [t, keys[t]])
            con.execute("DETACH snap")
        pending.append((t, src, None))

    key_hints = {}
    for con in (bcon, acon):
        try:
            key_hints.update({r[0]: list(r[1]) for r in con.execute(f"SELECT * FROM {INTERNAL}").fetchall()})
        except duckdb.Error:
            pass
    bcon.close()
    acon.close()

    ws = Workspace(bpath, apath, disp_b, disp_a)
    try:
        for t, rel, fmt in pending:
            ctx = TableContext(t, ws.columns("before", t), ws.columns("after", t))
            ctx.hint = _stem(t.split("::")[-1].split(".")[-1] if "::" in t else rel)
            ctx.configured_key = cfg.keys.get(t) or cfg.keys.get(rel) or key_hints.get(t) or []
            ctx.first_column_key = fmt == "fasta"
            ctx.schemaless = fmt in ("csv", "jsonl", "json", "fasta")
            find_key(ws, ctx)
            rows_before = ws.scalar(f"SELECT count(*) FROM before.main.{qi(t)}")
            fs = check_schema(ws, ctx)
            fs += check_rows(ws, ctx)
            fs += check_values(ws, ctx)
            fs += check_profiles(ws, ctx)
            for n in ctx.notes:
                notes.append({"target": rel, "table": t, "column": n.get("column"), "reason": n["reason"]})
            if not fs:
                other["reformatted"].append({"path": rel, "table": t,
                                             "note": "bytes changed but every row and value is identical "
                                                     "(order, quoting or formatting only)"})
            main = [f for f in fs if f.category != "distribution_shift"]
            shifts = [f for f in fs if f.category == "distribution_shift"]
            if main and shifts:   # keyless table: fold per-column profiles into the row-level finding
                main[0].details["column_profiles"] = {f.columns[0]: f.details.get("differences")
                                                      for f in shifts if f.columns}
                shifts = []
            for f in main + shifts:
                changes.append(_finding_to_change(f, rel, fmt, ctx, rows_before))
    finally:
        ws.close()

    for c in changes:
        c["sample"] = [jsonable(r) for r in c["sample"]]
    return {"changes": changes, "other_files": other, "could_not_verify": notes, "unchanged_targets": unchanged,
            "diff_dir": (Path(".datacanary") / "diffs" / pair).as_posix(),
            "errors": before.manifest.get("errors", []) + after.manifest.get("errors", [])}
