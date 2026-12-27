"""The deterministic checks. Every finding comes with the SQL that produced its evidence.

Adapted from parity (MIT, same author): https://github.com/Chahat05/parity
Here `before` is the snapshot taken before the agent ran and `after` the one taken after.

Order of work for one matched table:
  1. schema : columns removed or retyped by the run
  2. key    : find a key (configured, declared PK, else a unique non-null id-like column)
  3. rows   : with a key, removed / added / duplicated keys; without one, multiset EXCEPT ALL
  4. values : keyed diff of every shared column, then diagnose the change pattern in SQL
  5. profile: nulls, empties, whitespace, distinct, min/max, checksum per column (keyless tables)
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .findings import Finding
from .workspace import (INT_TYPES, Workspace, is_numeric, is_string, is_temporal, qi, ql)

SAMPLE = 5
DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y%m%d", "%d-%b-%Y", "%Y/%m/%d", "%d.%m.%Y",
                "%Y-%m-%d %H:%M:%S", "%m/%d/%Y %H:%M:%S"]


@dataclass
class TableContext:
    table: str
    src_cols: list[tuple[str, str]]
    tgt_cols: list[tuple[str, str]]
    key: list[str] = field(default_factory=list)
    key_source: str = ""
    tgt_has_dup_keys: bool = False
    notes: list[dict] = field(default_factory=list)   # things we could not verify
    hint: str = ""                                    # file stem / table name used for key inference
    configured_key: list[str] = field(default_factory=list)
    first_column_key: bool = False                    # FASTA etc.: first column is the record id
    schemaless: bool = False                          # CSV/JSON: column types are inferred, not declared

    @property
    def src_types(self):
        return {c.lower(): t for c, t in self.src_cols}

    @property
    def tgt_types(self):
        return {c.lower(): t for c, t in self.tgt_cols}

    @property
    def src_names(self):
        return {c.lower(): c for c, _ in self.src_cols}

    @property
    def tgt_names(self):
        return {c.lower(): c for c, _ in self.tgt_cols}

    @property
    def shared(self) -> list[str]:
        return [c.lower() for c, _ in self.src_cols if c.lower() in self.tgt_types]


def _finding(ws: Workspace, ctx_table: str, category: str, title: str, query: str, columns=None,
             pattern_query: str | None = None, confidence: float = 0.99, check: str = "", details=None,
             row_count: int | None = None) -> Finding:
    rows = ws.rows(query)
    pr = int(ws.scalar(pattern_query)) if pattern_query else None
    return Finding(table=ctx_table, category=category, title=title, query=query.strip(), sql=ws.repro(query),
                   row_count=len(rows) if row_count is None else row_count, columns=sorted(columns or []),
                   sample=rows[:SAMPLE], pattern_query=pattern_query.strip() if pattern_query else None,
                   pattern_result=pr, confidence=confidence, check=check, details=details or {})


# ------------------------------------------------------------------------------------------------
# 1. schema
# ------------------------------------------------------------------------------------------------
def _benign_type_change(s: str, t: str) -> bool:
    s, t = s.upper(), t.upper()
    if s == t:
        return True
    if s in INT_TYPES and t in INT_TYPES:
        return INT_TYPES[t] >= INT_TYPES[s]
    if s.startswith("DECIMAL") and t.startswith("DECIMAL"):
        try:
            sp, ss = (int(x) for x in s[8:-1].split(","))
            tp, ts = (int(x) for x in t[8:-1].split(","))
            return ts == ss and tp >= sp
        except ValueError:
            return False
    if s in INT_TYPES and t.startswith("DECIMAL"):
        return t.endswith(",0)")
    if s in ("FLOAT", "REAL") and t == "DOUBLE":
        return True
    if is_string(s) and is_string(t):
        return True
    return False


def _all_null(ws: Workspace, ctx: TableContext, lc: str) -> bool:
    """A column with no values gets its type from inference alone; its 'type change' is noise."""
    nb = ws.scalar(f"SELECT count({qi(ctx.src_names[lc])}) FROM {ws.ref('before', ctx.table)}")
    na = ws.scalar(f"SELECT count({qi(ctx.tgt_names[lc])}) FROM {ws.ref('after', ctx.table)}")
    return not nb or not na


def check_schema(ws: Workspace, ctx: TableContext) -> list[Finding]:
    out = []
    tt = ctx.tgt_types
    for col, styp in ctx.src_cols:
        lc = col.lower()
        q_cols = (f"SELECT 'before' AS side, column_name, data_type FROM duckdb_columns() "
                  f"WHERE database_name = 'before' AND table_name = {ql(ctx.table)} AND lower(column_name) = {ql(lc)}\n"
                  f"UNION ALL\n"
                  f"SELECT 'after', column_name, data_type FROM duckdb_columns() "
                  f"WHERE database_name = 'after' AND table_name = {ql(ctx.table)} AND lower(column_name) = {ql(lc)}")
        if lc not in tt:
            out.append(_finding(ws, ctx.table, "missing_column",
                                f"{ctx.table}: column {col} was removed", q_cols,
                                [lc], confidence=1.0, check="schema",
                                details={"before_type": styp},
                                row_count=1))
        elif not _benign_type_change(styp, tt[lc]) and ctx.schemaless:
            ctx.notes.append({"table": ctx.table, "column": col,
                              "reason": f"Column now parses as {tt[lc]} (was {styp}). The format has no declared "
                                        f"types, so this is inferred; value changes are compared after "
                                        f"normalizing numbers and listed separately."})
        elif not _benign_type_change(styp, tt[lc]) and not _all_null(ws, ctx, lc):
            out.append(_finding(ws, ctx.table, "type_change",
                                f"{ctx.table}: column {col} changed type {styp} -> {tt[lc]}", q_cols, [lc],
                                confidence=1.0, check="schema",
                                details={"before_type": styp, "after_type": tt[lc]}, row_count=1))
    for col, ttyp in ctx.tgt_cols:
        if col.lower() not in ctx.src_types:
            ctx.notes.append({"table": ctx.table, "column": col,
                              "reason": "Column was added by the run; there is nothing before to compare it with."})
    return out


# ------------------------------------------------------------------------------------------------
# 2. key discovery
# ------------------------------------------------------------------------------------------------
def _singular(name: str) -> str:
    if name.endswith("ies"):
        return name[:-3] + "y"
    if name.endswith("ses") or name.endswith("xes"):
        return name[:-2]
    if name.endswith("s"):
        return name[:-1]
    return name


ID_NAMES = ("id", "uuid", "guid", "key", "accession", "entry", "record_id", "row_id")


def _unique(ws: Workspace, ctx: TableContext, cols: list[str]) -> bool:
    c = ", ".join(qi(ctx.src_names[x]) for x in cols)
    nn = " AND ".join(f"{qi(ctx.src_names[x])} IS NOT NULL" for x in cols)
    return bool(ws.scalar(f"SELECT count(*) = (SELECT count(*) FROM (SELECT DISTINCT {c} FROM "
                          f"{ws.ref('before', ctx.table)})) AND count(*) FILTER (WHERE NOT ({nn})) = 0 "
                          f"FROM {ws.ref('before', ctx.table)}"))


def find_key(ws: Workspace, ctx: TableContext) -> None:
    """Pick the columns that identify a row. Order: configured key, declared PK, id-like column."""
    if ctx.configured_key:
        want = [k.lower() for k in ctx.configured_key]
        if all(k in ctx.src_types and k in ctx.tgt_types for k in want):
            ctx.key, ctx.key_source = want, "configured in datacanary.toml"
            return
        ctx.notes.append({"table": ctx.table, "column": None,
                          "reason": f"Configured key {ctx.configured_key} is not present before and after."})
    for side in ("before", "after"):
        pk = ws.primary_key(side, ctx.table)
        if pk and all(c.lower() in ctx.tgt_types and c.lower() in ctx.src_types for c in pk):
            ctx.key = [c.lower() for c in pk]
            ctx.key_source = f"declared primary key ({side})"
            return
    hint = (ctx.hint or ctx.table).lower()
    shared = [c.lower() for c, _ in ctx.src_cols if c.lower() in ctx.tgt_types]
    cands = [f"{_singular(hint)}_id", f"{hint}_id", *ID_NAMES]
    cands += [c for c in shared if c.endswith(("_id", "id")) and c not in cands]
    if shared and ctx.first_column_key:
        cands.insert(0, shared[0])
    for cand in cands:
        if cand in ctx.src_types and cand in ctx.tgt_types and _unique(ws, ctx, [cand]):
            ctx.key = [cand]
            ctx.key_source = f"inferred: {cand} is unique and non-null before the run"
            return
    ctx.notes.append({"table": ctx.table, "column": None,
                      "reason": "No unique id column, so rows cannot be matched one-to-one. Compared as a "
                                "multiset of whole rows plus per-column profiles; an edited row shows up as "
                                "one row removed and one added. Set a key in datacanary.toml to fix this."})


# ------------------------------------------------------------------------------------------------
# 3. rows
# ------------------------------------------------------------------------------------------------
def _key_expr(ctx: TableContext, alias: str, names) -> str:
    return ", ".join(f"{alias}.{qi(names[k])}" for k in ctx.key)


def _key_join(ctx: TableContext) -> str:
    return " AND ".join(f"s.{qi(ctx.src_names[k])} = t.{qi(ctx.tgt_names[k])}" for k in ctx.key)


def check_rows(ws: Workspace, ctx: TableContext) -> list[Finding]:
    out = []
    src, tgt = ws.ref("before", ctx.table), ws.ref("after", ctx.table)
    if not ctx.key:
        return _check_rows_multiset(ws, ctx)
    sk, tk = _key_expr(ctx, "s", ctx.src_names), _key_expr(ctx, "t", ctx.tgt_names)
    join = _key_join(ctx)

    q_missing = (f"SELECT {sk} FROM {src} s\nWHERE NOT EXISTS (SELECT 1 FROM {tgt} t WHERE {join})\nORDER BY {sk}")
    n = ws.scalar(f"SELECT count(*) FROM ({q_missing})")
    if n:
        src_n = ws.scalar(f"SELECT count(*) FROM {src}")
        out.append(_finding(ws, ctx.table, "dropped_rows",
                            f"{ctx.table}: {n} of {src_n} rows removed", q_missing,
                            check="rows", confidence=1.0, details={"missing": n, "before_rows": src_n}))

    q_extra = (f"SELECT {tk} FROM {tgt} t\nWHERE NOT EXISTS (SELECT 1 FROM {src} s WHERE {join})\nORDER BY {tk}")
    n = ws.scalar(f"SELECT count(*) FROM ({q_extra})")
    if n:
        out.append(_finding(ws, ctx.table, "extra_rows", f"{ctx.table}: {n} rows added", q_extra, check="rows", confidence=1.0, details={"extra": n}))

    tkeys = ", ".join(qi(ctx.tgt_names[k]) for k in ctx.key)
    q_dup = (f"SELECT {tkeys}, count(*) AS copies FROM {tgt}\nGROUP BY {tkeys}\nHAVING count(*) > 1\n"
             f"ORDER BY {tkeys}")
    n = ws.scalar(f"SELECT count(*) FROM ({q_dup})")
    skeys = ", ".join(qi(ctx.src_names[k]) for k in ctx.key)
    n_src = ws.scalar(f"SELECT count(*) FROM (SELECT {skeys} FROM {src} GROUP BY {skeys} HAVING count(*) > 1)")
    if n:
        ctx.tgt_has_dup_keys = True
    if n and n > n_src:
        extra = ws.scalar(f"SELECT sum(copies - 1) FROM ({q_dup})")
        out.append(_finding(ws, ctx.table, "duplicated_rows",
                            f"{ctx.table}: {n} keys now appear more than once ({extra} extra rows)",
                            q_dup, check="rows", confidence=1.0,
                            details={"duplicate_keys": n, "extra_rows": int(extra), "before_duplicate_keys": n_src}))
        ctx.notes.append({"table": ctx.table, "column": None,
                          "reason": f"{n} keys are duplicated after the run; value comparisons used one copy per key."})
    return out


def norm_expr(expr: str, typ: str, other: str) -> str:
    """Comparable text for a value whose column type differs between snapshots ("18" vs 18.0)."""
    if typ == other:
        return expr
    if is_numeric(typ) or is_numeric(other):
        return f"coalesce(CAST(TRY_CAST({expr} AS DOUBLE) AS VARCHAR), CAST({expr} AS VARCHAR))"
    return f"CAST({expr} AS VARCHAR)"


def _check_rows_multiset(ws: Workspace, ctx: TableContext) -> list[Finding]:
    out = []
    src, tgt = ws.ref("before", ctx.table), ws.ref("after", ctx.table)
    st, tt = ctx.src_types, ctx.tgt_types
    if not ctx.shared:
        # nothing in common (e.g. the file was emptied to 0 bytes or rewritten with other columns): rows
        # cannot be matched, so compare counts. Every before-row is gone when the after-table is empty.
        ns, nt = ws.scalar(f"SELECT count(*) FROM {src}"), ws.scalar(f"SELECT count(*) FROM {tgt}")
        if ns and not nt:
            out.append(_finding(ws, ctx.table, "dropped_rows",
                                f"{ctx.table}: all {ns} rows removed (the file has no rows or columns left)",
                                f"SELECT * FROM {src}", check="rows-multiset", confidence=1.0, row_count=ns,
                                details={"missing": ns, "before_rows": ns, "after_rows": 0}))
        elif ns or nt:
            out.append(_finding(ws, ctx.table, "row_count_mismatch" if nt < ns else "content_mismatch",
                                f"{ctx.table}: no columns in common ({ns} rows before, {nt} after); every row "
                                f"changed", f"SELECT * FROM {src}", check="rows-multiset", confidence=0.9,
                                row_count=ns, details={"only_before": ns, "only_after": nt, "before_rows": ns,
                                                       "after_rows": nt}))
        return out
    sc = ", ".join(f"{norm_expr(qi(ctx.src_names[c]), st[c], tt[c])} AS {qi(c)}" for c in ctx.shared)
    tc = ", ".join(f"{norm_expr(qi(ctx.tgt_names[c]), tt[c], st[c])} AS {qi(c)}" for c in ctx.shared)
    ns, nt = ws.scalar(f"SELECT count(*) FROM {src}"), ws.scalar(f"SELECT count(*) FROM {tgt}")
    q_b = f"SELECT {sc} FROM {src}\nEXCEPT ALL\nSELECT {tc} FROM {tgt}"
    q_a = f"SELECT {tc} FROM {tgt}\nEXCEPT ALL\nSELECT {sc} FROM {src}"
    nb = ws.scalar(f"SELECT count(*) FROM ({q_b})")
    na = ws.scalar(f"SELECT count(*) FROM ({q_a})")
    if nb and not na:
        out.append(_finding(ws, ctx.table, "dropped_rows",
                            f"{ctx.table}: {nb} of {ns} rows removed (matched as whole rows; no key)", q_b,
                            check="rows-multiset", confidence=1.0,
                            details={"missing": nb, "before_rows": ns, "after_rows": nt}))
    elif na and not nb:
        out.append(_finding(ws, ctx.table, "extra_rows", f"{ctx.table}: {na} rows added (no key)", q_a,
                            check="rows-multiset", confidence=1.0, details={"extra": na}))
    elif na and nb:
        q = (f"(SELECT 'only_before' AS side, * FROM ({q_b}))\nUNION ALL\n"
             f"(SELECT 'only_after' AS side, * FROM ({q_a}))")
        title = (f"{ctx.table}: {nb} rows no longer present and {na} new or edited rows "
                 f"({ns} rows before, {nt} after; no key to pair them)")
        out.append(_finding(ws, ctx.table, "row_count_mismatch" if nt < ns else "content_mismatch", title, q,
                            check="rows-multiset", confidence=0.9, row_count=nb if nt < ns else na + nb,
                            details={"only_before": nb, "only_after": na, "before_rows": ns, "after_rows": nt}))
    return out


# ------------------------------------------------------------------------------------------------
# 4. values: keyed diff + pattern diagnosis
# ------------------------------------------------------------------------------------------------
def _from_join(ws: Workspace, ctx: TableContext) -> str:
    tgt = ws.ref("after", ctx.table)
    if ctx.tgt_has_dup_keys:
        keys = ", ".join(qi(ctx.tgt_names[k]) for k in ctx.key)
        tgt = f"(SELECT * FROM {tgt} QUALIFY row_number() OVER (PARTITION BY {keys}) = 1)"
    return f"FROM {ws.ref('before', ctx.table)} s\nJOIN {tgt} t ON {_key_join(ctx)}"


def _cols(ctx: TableContext, c: str) -> tuple[str, str]:
    return f"s.{qi(ctx.src_names[c])}", f"t.{qi(ctx.tgt_names[c])}"


def _mismatch(ctx: TableContext, c: str) -> str:
    s, t = _cols(ctx, c)
    st, tt = ctx.src_types[c], ctx.tgt_types[c]
    if st == tt:
        return f"{s} IS DISTINCT FROM {t}"
    return f"{norm_expr(s, st, tt)} IS DISTINCT FROM {norm_expr(t, tt, st)}"


def _diff_query(ws, ctx, cols: list[str], where: str) -> str:
    sel = [_key_expr(ctx, "s", ctx.src_names)]
    for c in cols:
        s, t = _cols(ctx, c)
        sel.append(f"{s} AS {qi('before_' + c)}, {t} AS {qi('after_' + c)}")
        if is_string(ctx.src_types[c]) and is_string(ctx.tgt_types[c]):
            sel.append(f"length({s}) AS {qi('before_len')}, length({t}) AS {qi('after_len')}"
                       if len(cols) == 1 else
                       f"length({s}) AS {qi('before_len_' + c)}, length({t}) AS {qi('after_len_' + c)}")
    return f"SELECT {', '.join(sel)}\n{_from_join(ws, ctx)}\nWHERE {where}\nORDER BY {_key_expr(ctx, 's', ctx.src_names)}"


def _pattern_query(ws, ctx, where_mismatch: str, predicate: str) -> str:
    return (f"SELECT count(*) AS rows_not_explained\n{_from_join(ws, ctx)}\n"
            f"WHERE ({where_mismatch}) AND NOT coalesce(({predicate}), false)")


def _fails(ws, ctx, where_mismatch, predicate) -> int:
    try:
        return int(ws.scalar(_pattern_query(ws, ctx, where_mismatch, predicate)))
    except Exception:  # predicate not applicable to these types
        return -1


def _candidates(ws, ctx: TableContext, c: str, mm: str, fk_parent: tuple | None):
    """Yield (category, predicate, details) in order of specificity, for one column's mismatches."""
    s, t = _cols(ctx, c)
    st, tt = ctx.src_types[c].upper(), ctx.tgt_types[c].upper()
    yield "emptied_values", f"{s} IS NOT NULL AND {t} IS NULL" + (
        f" OR (length(CAST({s} AS VARCHAR)) > 0 AND CAST({t} AS VARCHAR) = '')" if is_string(tt) else ""), {}
    if is_string(st) and is_string(tt):
        yield "null_to_empty", f"{s} IS NULL AND {t} = ''", {}
        yield "empty_to_null", f"{s} = '' AND {t} IS NULL", {}
        yield "case_whitespace", f"lower(trim({s})) = lower(trim({t}))", {}
        maxlen = ws.scalar(f"SELECT max(length({t})) {_from_join(ws, ctx)} WHERE {mm}")
        yield "truncated_string", f"length({t}) < length({s}) AND starts_with({s}, {t})", \
            {"after_max_length": maxlen}
        yield "shortened_values", f"length({t}) < length({s})", {}
        # same dates, different text format
        for fs in DATE_FORMATS:
            for ft in DATE_FORMATS:
                if fs == ft:
                    continue
                pred = (f"try_strptime({s}, {ql(fs)}) IS NOT NULL AND "
                        f"try_strptime({s}, {ql(fs)}) = try_strptime({t}, {ql(ft)})")
                ok = ws.scalar(f"SELECT count(*) FILTER (WHERE NOT coalesce(({pred}), false)) = 0 "
                               f"{_from_join(ws, ctx)} WHERE {mm}")
                if ok:
                    yield "date_format", pred, {"before_format": fs, "after_format": ft}
    if st.startswith("TIMESTAMP") and tt.startswith("TIMESTAMP"):
        offsets = [r[0] for r in ws.con.execute(
            f"SELECT DISTINCT date_diff('minute', {s}, {t}) / 60.0 {_from_join(ws, ctx)} WHERE {mm} "
            f"ORDER BY 1 LIMIT 5").fetchall()]
        yield "timezone_shift", (f"date_diff('minute', {s}, {t}) % 60 = 0 AND "
                                 f"abs(date_diff('minute', {s}, {t})) BETWEEN 60 AND 840"), \
            {"offset_hours": [float(o) for o in offsets if o is not None]}
    if is_temporal(st) and is_temporal(tt):
        yield "off_by_one_date", f"abs(date_diff('day', CAST({s} AS DATE), CAST({t} AS DATE))) = 1 AND " \
                                 f"CAST({s} AS TIME) = CAST({t} AS TIME)" if st.startswith("TIMESTAMP") else \
            f"abs(date_diff('day', {s}, {t})) = 1", {}
    if is_numeric(st) and is_numeric(tt):
        yield "decimal_rounding", (f"abs({s} - {t}) < 1 AND ({t} = round({s}, 0) OR {t} = round({s}, 1) "
                                   f"OR {t} = trunc({s}))"), {}
    if fk_parent:
        ptable, pkey = fk_parent
        yield "orphaned_fk", (f"{t} IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {ws.ref('after', ptable)} p "
                              f"WHERE p.{qi(pkey)} = {t})"), {"parent": f"{ptable}.{pkey}"}
    # consistent code re-mapping on a low-cardinality column
    pairs = ws.con.execute(f"SELECT {s}, {t}, count(*) {_from_join(ws, ctx)} WHERE {mm} GROUP BY 1, 2 "
                           f"ORDER BY 3 DESC LIMIT 21").fetchall()
    srcvals = [p[0] for p in pairs]
    if pairs and len(pairs) <= 20 and len(set(srcvals)) == len(srcvals) and None not in srcvals:
        lit = lambda v: ql(v) if isinstance(v, str) else ("NULL" if v is None else str(v))  # noqa: E731
        conds = " OR ".join(f"({s} = {lit(a)} AND {t} IS NOT DISTINCT FROM {lit(b)})" for a, b, _ in pairs)
        in_list = ", ".join(lit(a) for a in srcvals)
        # every row carrying a mapped source value must have been changed
        unchanged = ws.scalar(f"SELECT count(*) {_from_join(ws, ctx)} WHERE {s} IN ({in_list}) AND NOT ({mm})")
        if unchanged == 0:
            yield "code_mapping", conds, {"mapping": {str(a): (None if b is None else str(b)) for a, b, _ in pairs}}


VALUE_TITLES = {
    "truncated_string": "values in {c} cut short",
    "shortened_values": "values in {c} shortened",
    "emptied_values": "values in {c} emptied",
    "null_to_empty": "NULLs in {c} turned into empty strings",
    "empty_to_null": "empty strings in {c} turned into NULL",
    "case_whitespace": "values in {c} changed case or whitespace",
    "decimal_rounding": "values in {c} rounded",
    "code_mapping": "values in {c} recoded",
    "date_format": "values in {c} reformatted as dates",
}


def _lossy(ws, ctx: TableContext, c: str, mm: str) -> dict:
    """How many changed values lost content: became NULL/empty, or got shorter (strings)."""
    s, t = _cols(ctx, c)
    shorter = (f"length(CAST({t} AS VARCHAR)) < length(CAST({s} AS VARCHAR))")
    empty = f"({t} IS NULL OR CAST({t} AS VARCHAR) = '')"
    r = ws.rows(f"SELECT count(*) FILTER (WHERE {s} IS NOT NULL AND CAST({s} AS VARCHAR) <> '' AND {empty}) "
                f"AS emptied, count(*) FILTER (WHERE NOT {empty} AND {shorter}) AS shortened, "
                f"median(1 - length(CAST({t} AS VARCHAR)) / length(CAST({s} AS VARCHAR))) "
                f"FILTER (WHERE NOT {empty} AND {shorter}) AS median_shrink "
                f"{_from_join(ws, ctx)} WHERE {mm}")[0]
    if not is_string(ctx.tgt_types[c]) and not is_string(ctx.src_types[c]):
        r["shortened"], r["median_shrink"] = 0, None
    out = {"lossy_rows": int(r["emptied"] or 0) + int(r["shortened"] or 0),
           "emptied_rows": int(r["emptied"] or 0), "shortened_rows": int(r["shortened"] or 0)}
    if r["median_shrink"] is not None:
        out["median_length_loss_pct"] = round(100 * float(r["median_shrink"]), 1)
    return out


def check_values(ws: Workspace, ctx: TableContext, fks: dict | None = None) -> list[Finding]:
    fks = fks or {}
    if not ctx.key:
        return []
    cols = [c for c in ctx.shared if c not in ctx.key]
    if not cols:
        return []
    counts = ws.rows("SELECT " + ", ".join(f"count(*) FILTER (WHERE {_mismatch(ctx, c)}) AS {qi(c)}" for c in cols)
                     + f"\n{_from_join(ws, ctx)}")[0]
    bad = [c for c in cols if counts[c]]
    out: list[Finding] = []
    done: set[str] = set()

    # swapped column pairs first: both columns mismatch and each holds the other's source values
    for i, a in enumerate(bad):
        for b in bad[i + 1:]:
            if a in done or b in done:
                continue
            if ctx.src_types[a] != ctx.src_types[b] or ctx.tgt_types[a] != ctx.tgt_types[b]:
                continue
            sa, ta = _cols(ctx, a)
            sb, tb = _cols(ctx, b)
            mm = f"({_mismatch(ctx, a)}) OR ({_mismatch(ctx, b)})"
            pred = f"{ta} IS NOT DISTINCT FROM {sb} AND {tb} IS NOT DISTINCT FROM {sa}"
            if _fails(ws, ctx, mm, pred) == 0:
                out.append(_finding(ws, ctx.table, "swapped_columns",
                                    f"{ctx.table}: columns {a} and {b} were swapped",
                                    _diff_query(ws, ctx, [a, b], mm), [a, b],
                                    pattern_query=_pattern_query(ws, ctx, mm, pred), check="values"))
                done |= {a, b}

    for c in bad:
        if c in done:
            continue
        mm = _mismatch(ctx, c)
        chosen = None
        for category, pred, details in _candidates(ws, ctx, c, mm, fks.get((ctx.table, c))):
            if _fails(ws, ctx, mm, pred) == 0:
                chosen = (category, pred, details)
                break
        q = _diff_query(ws, ctx, [c], mm)
        lossy = _lossy(ws, ctx, c, mm)
        if chosen:
            category, pred, details = chosen
            phrase = VALUE_TITLES.get(category, "values changed in {c} (" + category.replace("_", " ") + ")")
            out.append(_finding(ws, ctx.table, category, f"{ctx.table}: {counts[c]} " + phrase.format(c=c), q, [c],
                                pattern_query=_pattern_query(ws, ctx, mm, pred), check="values",
                                details={**details, "mismatched_rows": counts[c], **lossy}))
        else:
            out.append(_finding(ws, ctx.table, "value_mismatch",
                                f"{ctx.table}: {counts[c]} values changed in {c}", q, [c],
                                confidence=0.95, check="values", details={"mismatched_rows": counts[c], **lossy}))
    return out


# ------------------------------------------------------------------------------------------------
# 5. profiles (null / whitespace / distribution / checksum)
# ------------------------------------------------------------------------------------------------
def profile_sql(ws: Workspace, side: str, table: str, cols: list[tuple[str, str]]) -> str:
    parts = []
    for name, typ in cols:
        c = qi(name)
        str_stats = (f"count(*) FILTER (WHERE {c} = '') AS empty_strings, "
                     f"count(*) FILTER (WHERE {c} <> trim({c})) AS untrimmed, "
                     f"max(length({c})) AS max_length") if is_string(typ) else \
            "NULL::BIGINT AS empty_strings, NULL::BIGINT AS untrimmed, NULL::BIGINT AS max_length"
        parts.append(f"SELECT {ql(name)} AS column_name, {ql(typ)} AS data_type, count(*) AS row_count, "
                     f"count(*) - count({c}) AS nulls, count(DISTINCT {c}) AS distinct_values, {str_stats}, "
                     f"CAST(min({c}) AS VARCHAR) AS min_value, CAST(max({c}) AS VARCHAR) AS max_value, "
                     f"CAST(sum(hash(CAST({c} AS VARCHAR))::HUGEINT) AS VARCHAR) AS checksum "
                     f"FROM {ws.ref(side, table)}")
    return "\nUNION ALL\n".join(parts)


def profile(ws: Workspace, side: str, table: str) -> list[dict]:
    cols = ws.columns(side, table)
    return ws.rows(profile_sql(ws, side, table, cols)) if cols else []


def check_profiles(ws: Workspace, ctx: TableContext) -> list[Finding]:
    """Column-level distribution check. Used where no key exists (keyed tables get the row-level diff)."""
    if ctx.key:
        return []
    out = []
    sp = {r["column_name"].lower(): r for r in profile(ws, "before", ctx.table)}
    tp = {r["column_name"].lower(): r for r in profile(ws, "after", ctx.table)}
    fields = ["row_count", "nulls", "distinct_values", "empty_strings", "untrimmed", "max_length", "min_value",
              "max_value", "checksum"]
    for c in ctx.shared:
        diffs = {f: {"before": sp[c][f], "after": tp[c][f]} for f in fields if sp[c][f] != tp[c][f]}
        if diffs:
            sname, tname = ctx.src_names[c], ctx.tgt_names[c]
            q = (f"SELECT * FROM (\n{profile_sql(ws, 'before', ctx.table, [(sname, ctx.src_types[c])])}\n) "
                 f"CROSS JOIN (SELECT 'before' AS side)\nUNION ALL\nSELECT * FROM (\n"
                 f"{profile_sql(ws, 'after', ctx.table, [(tname, ctx.tgt_types[c])])}\n) "
                 f"CROSS JOIN (SELECT 'after' AS side)")
            out.append(_finding(ws, ctx.table, "distribution_shift",
                                f"{ctx.table}.{c}: profile differs ({', '.join(diffs)})", q, [c],
                                check="profile", confidence=0.7, details={"differences": diffs}))
    return out
