"""One DuckDB session with two snapshots attached read-only as `before` and `after`.

Adapted from parity (MIT, same author).
"""
from __future__ import annotations

import datetime as _dt
import decimal
import uuid
from pathlib import Path

import duckdb

INT_TYPES = {"TINYINT": 1, "SMALLINT": 2, "INTEGER": 4, "BIGINT": 8, "HUGEINT": 16}
STRING_TYPES = ("VARCHAR", "TEXT", "STRING", "CHAR")


def qi(name: str) -> str:
    """Quote an identifier."""
    return '"' + str(name).replace('"', '""') + '"'


def ql(value) -> str:
    """Quote a string literal."""
    return "'" + str(value).replace("'", "''") + "'"


def is_string(t: str) -> bool:
    return t.upper().startswith(STRING_TYPES)


def is_numeric(t: str) -> bool:
    u = t.upper()
    return u in INT_TYPES or u.startswith(("DECIMAL", "NUMERIC", "DOUBLE", "FLOAT", "REAL")) or (
        u.startswith("U") and u[1:] in INT_TYPES)


def is_temporal(t: str) -> bool:
    return t.upper().startswith(("DATE", "TIMESTAMP"))


def jsonable(v):
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat(sep=" ") if isinstance(v, _dt.datetime) else v.isoformat()
    if isinstance(v, decimal.Decimal):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        return v.hex()
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, int) and abs(v) > 2**53:
        return str(v)
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, str) and len(v) > 300:
        return v[:300] + f"... [{len(v)} chars]"
    return v


class Workspace:
    """`before` and `after` are snapshot table databases (DuckDB files). `display_*` are the paths
    printed in reproducible SQL (relative to the project root, so receipts are portable)."""

    def __init__(self, before: str | Path, after: str | Path, display_before: str | None = None,
                 display_after: str | None = None):
        self.con = duckdb.connect()
        self.con.execute(f"ATTACH {ql(before)} AS before (READ_ONLY)")
        self.con.execute(f"ATTACH {ql(after)} AS after (READ_ONLY)")
        self.preamble = (f"ATTACH {ql(display_before or before)} AS before (READ_ONLY);\n"
                         f"ATTACH {ql(display_after or after)} AS after (READ_ONLY);")
        self.con.execute("SET enable_external_access = false")
        self.con.execute("SET lock_configuration = true")

    def close(self):
        self.con.close()

    # -- running SQL -----------------------------------------------------------------------
    def rows(self, sql: str, params=None) -> list[dict]:
        cur = self.con.execute(sql, params or [])
        cols = [d[0] for d in cur.description]
        return [{c: jsonable(v) for c, v in zip(cols, r)} for r in cur.fetchall()]

    def scalar(self, sql: str, params=None):
        r = self.con.execute(sql, params or []).fetchone()
        return None if r is None else r[0]

    def repro(self, query: str) -> str:
        """The query with the ATTACH lines in front, runnable as-is in the DuckDB CLI."""
        return f"{self.preamble}\n{query.strip()};"

    # -- catalog -----------------------------------------------------------------------------
    def tables(self, side: str) -> list[str]:
        return [r[0] for r in self.con.execute(
            "SELECT table_name FROM duckdb_tables() WHERE database_name = ? AND schema_name = 'main' "
            "ORDER BY table_name", [side]).fetchall()]

    def columns(self, side: str, table: str) -> list[tuple[str, str]]:
        return [(r[0], r[1]) for r in self.con.execute(
            "SELECT column_name, data_type FROM duckdb_columns() WHERE database_name = ? AND schema_name = 'main' "
            "AND table_name = ? ORDER BY column_index", [side, table]).fetchall()]

    def primary_key(self, side: str, table: str) -> list[str]:
        r = self.con.execute(
            "SELECT constraint_column_names FROM duckdb_constraints() WHERE database_name = ? "
            "AND schema_name = 'main' AND table_name = ? AND constraint_type = 'PRIMARY KEY'",
            [side, table]).fetchone()
        return list(r[0]) if r else []

    def ref(self, side: str, table: str) -> str:
        return f"{side}.main.{qi(table)}"
