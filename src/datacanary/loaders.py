"""Turn data files and database tables into DuckDB tables so two versions can be compared.

Every loader writes into a DuckDB connection under a table name chosen by the caller. Nothing here
needs network access or a DuckDB extension: SQLite is read with Python's sqlite3 module and Postgres
with psycopg (optional extra), so datacanary works offline and behind proxies.
"""
from __future__ import annotations

import gzip
import re
import sqlite3
from pathlib import Path
from typing import Callable, Iterable, Iterator

import duckdb

from .engine.workspace import qi, ql

FASTA_EXT = (".fasta", ".fa", ".faa", ".fna", ".ffn", ".fas", ".frn", ".mpfa")
CSV_EXT = (".csv", ".tsv", ".tab", ".psv")
JSONL_EXT = (".jsonl", ".ndjson")
JSON_EXT = (".json",)
PARQUET_EXT = (".parquet", ".pq")
DB_EXT = (".sqlite", ".sqlite3", ".db", ".db3", ".duckdb", ".ddb")
COMPRESSED = (".gz",)


def _strip_gz(name: str) -> tuple[str, bool]:
    n = name.lower()
    if n.endswith(COMPRESSED):
        return n[:-3], True
    return n, False


def sniff_db(path: Path) -> str | None:
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return None
    if head.startswith(b"SQLite format 3\x00"):
        return "sqlite"
    if head[8:12] == b"DUCK":
        return "duckdb"
    return None


def detect_format(path: Path, name: str | None = None) -> str | None:
    """Return csv | jsonl | json | parquet | fasta | sqlite | duckdb, or None for files we only hash.

    `name` is the original file name when `path` is a content-addressed object without an extension.
    """
    n, _gz = _strip_gz(name or path.name)
    if n.endswith(CSV_EXT):
        return "csv"
    if n.endswith(JSONL_EXT):
        return "jsonl"
    if n.endswith(JSON_EXT):
        return "json"
    if n.endswith(PARQUET_EXT):
        return "parquet"
    if n.endswith(FASTA_EXT):
        return "fasta"
    if n.endswith(DB_EXT):
        return sniff_db(path) or ("duckdb" if n.endswith((".duckdb", ".ddb")) else None)
    return None


# ---------------------------------------------------------------------------------------------
# FASTA
# ---------------------------------------------------------------------------------------------
def _open_text(path: Path, gz: bool):
    return gzip.open(path, "rt", errors="replace") if gz else open(path, errors="replace")


def read_fasta(path: Path, gz: bool = False) -> Iterator[tuple[str, str, str, str]]:
    """Yield (accession, id, description, sequence). id is the first word of the header line."""
    header, seq = None, []
    with _open_text(path, gz) as fh:
        for line in fh:
            line = line.rstrip("\r\n")
            if line.startswith(">"):
                if header is not None:
                    yield _rec(header, seq)
                header, seq = line[1:], []
            elif header is not None:
                seq.append(line.strip())
    if header is not None:
        yield _rec(header, seq)


_UNIPROT = re.compile(r"^(?:sp|tr)\|([^|]+)\|")


def _rec(header: str, seq: list[str]) -> tuple[str, str, str, str]:
    """(accession, id, description, sequence). accession is the UniProt accession when the id looks
    like sp|P69905|HBA_HUMAN, else the id itself; it is the row key, so reformatting headers shows up
    as a header change, not as every record removed and re-added."""
    parts = header.split(None, 1)
    rid = parts[0] if parts else ""
    m = _UNIPROT.match(rid)
    acc = m.group(1) if m else rid.split("|")[0]
    return (acc, rid, parts[1] if len(parts) > 1 else "", "".join(seq))


# ---------------------------------------------------------------------------------------------
# row-wise loading for SQLite / Postgres (no DuckDB extensions needed)
# ---------------------------------------------------------------------------------------------
def _duck_type(decl: str) -> str:
    d = (decl or "").upper()
    if "INT" in d:
        return "BIGINT"
    if any(x in d for x in ("REAL", "FLOA", "DOUB")):
        return "DOUBLE"
    if "NUMERIC" in d or "DECIMAL" in d:
        return "DOUBLE"
    if "BOOL" in d:
        return "BOOLEAN"
    if d.startswith("TIMESTAMP") or d == "DATETIME":
        return "TIMESTAMP"
    if d == "DATE":
        return "DATE"
    if "BLOB" in d or "BYTEA" in d:
        return "BLOB"
    return "VARCHAR"


def load_rows(con: duckdb.DuckDBPyConnection, table: str, cols: list[tuple[str, str]],
              rows: Callable[[], Iterable[tuple]], pk: list[str] | None = None) -> int:
    """Create `table` with the given (name, duckdb_type) columns and insert rows.

    If a typed insert fails (SQLite allows any value in any column) the table is rebuilt with every
    column as VARCHAR, so the snapshot never fails on dirty data.
    """
    def create(typed: bool):
        con.execute(f"DROP TABLE IF EXISTS {qi(table)}")
        defs = ", ".join(f"{qi(c)} {t if typed else ('BLOB' if t == 'BLOB' else 'VARCHAR')}" for c, t in cols)
        con.execute(f"CREATE TABLE {qi(table)} ({defs})")
        ph = ", ".join("?" for _ in cols)
        n, batch = 0, []
        for r in rows():
            batch.append(tuple(r) if typed else tuple(v if isinstance(v, (bytes, type(None))) else str(v)
                                                     for v in r))
            if len(batch) >= 5000:
                con.executemany(f"INSERT INTO {qi(table)} VALUES ({ph})", batch)
                n, batch = n + len(batch), []
        if batch:
            con.executemany(f"INSERT INTO {qi(table)} VALUES ({ph})", batch)
            n += len(batch)
        return n

    if not cols:
        con.execute(f"CREATE OR REPLACE TABLE {qi(table)} (_empty INTEGER)")
        return 0
    try:
        return create(True)
    except (duckdb.Error, ValueError, TypeError, OverflowError):
        return create(False)


def _sqlite_tables(path: Path) -> list[str]:
    with sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True) as c:
        return [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE "
                                        "'sqlite_%' ORDER BY name")]


def load_sqlite(con, path: Path, prefix: str) -> list[str]:
    out = []
    src = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    try:
        for t in _sqlite_tables(path):
            info = src.execute(f"PRAGMA table_info({qi(t)})").fetchall()
            cols = [(r[1], _duck_type(r[2])) for r in info]
            pk = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
            name = f"{prefix}::{t}"
            load_rows(con, name, cols, lambda t=t: src.execute(f"SELECT * FROM {qi(t)}"))
            if pk:
                _remember_pk(con, name, pk)
            out.append(name)
    finally:
        src.close()
    return out


def load_duckdb(con, path: Path, prefix: str) -> list[str]:
    out = []
    alias = "dc_src"
    con.execute(f"ATTACH {ql(str(path))} AS {alias} (READ_ONLY)")
    try:
        tables = con.execute("SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = ? "
                             "ORDER BY 1, 2", [alias]).fetchall()
        for schema, t in tables:
            name = f"{prefix}::{t}" if schema == "main" else f"{prefix}::{schema}.{t}"
            con.execute(f"CREATE OR REPLACE TABLE {qi(name)} AS SELECT * FROM {alias}.{qi(schema)}.{qi(t)}")
            pk = con.execute("SELECT constraint_column_names FROM duckdb_constraints() WHERE database_name = ? "
                             "AND schema_name = ? AND table_name = ? AND constraint_type = 'PRIMARY KEY'",
                             [alias, schema, t]).fetchone()
            if pk:
                _remember_pk(con, name, list(pk[0]))
            out.append(name)
    finally:
        con.execute(f"DETACH {alias}")
    return out


def _remember_pk(con, table: str, pk: list[str]) -> None:
    con.execute("CREATE TABLE IF NOT EXISTS _datacanary_keys (table_name VARCHAR, key_columns VARCHAR[])")
    con.execute("DELETE FROM _datacanary_keys WHERE table_name = ?", [table])
    con.execute("INSERT INTO _datacanary_keys VALUES (?, ?)", [table, pk])


def stored_keys(con, alias: str) -> dict[str, list[str]]:
    try:
        return {r[0]: list(r[1]) for r in con.execute(f"SELECT * FROM {alias}.main._datacanary_keys").fetchall()}
    except duckdb.Error:
        return {}


# ---------------------------------------------------------------------------------------------
# Postgres (optional: pip install "datacanary[postgres]")
# ---------------------------------------------------------------------------------------------
def parse_pg(spec: str) -> tuple[str, list[str] | None]:
    """'postgresql://u@h/db?tables=public.a,b' -> (dsn without the tables param, ['public.a', 'public.b'])."""
    from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
    u = urlparse(spec)
    q = parse_qs(u.query)
    tables = None
    if "tables" in q:
        tables = [t.strip() for v in q.pop("tables") for t in v.split(",") if t.strip()]
    dsn = urlunparse(u._replace(query=urlencode({k: v[0] for k, v in q.items()})))
    return dsn, tables


def pg_label(spec: str) -> str:
    from urllib.parse import urlparse
    u = urlparse(spec)
    return f"postgres:{u.hostname or 'localhost'}/{(u.path or '/').lstrip('/') or 'postgres'}"


def load_postgres(con, spec: str, connect=None) -> list[str]:
    """Copy tables from Postgres into `con`. `connect` is injectable for tests."""
    dsn, tables = parse_pg(spec)
    if connect is None:
        try:
            import psycopg  # type: ignore
        except ImportError as e:  # pragma: no cover - depends on the environment
            raise RuntimeError('Postgres targets need psycopg: pip install "datacanary[postgres]"') from e
        connect = psycopg.connect
    label = pg_label(spec)
    out = []
    with connect(dsn) as pg:
        cur = pg.cursor()
        if not tables:
            cur.execute("SELECT table_schema || '.' || table_name FROM information_schema.tables "
                        "WHERE table_type = 'BASE TABLE' AND table_schema NOT IN ('pg_catalog', "
                        "'information_schema') ORDER BY 1")
            tables = [r[0] for r in cur.fetchall()]
        for full in tables:
            schema, _, t = full.rpartition(".")
            schema = schema or "public"
            cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = %s "
                        "AND table_name = %s ORDER BY ordinal_position", (schema, t))
            cols = [(c, _duck_type(dt)) for c, dt in cur.fetchall()]
            cur.execute("SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND "
                        "a.attnum = ANY(i.indkey) WHERE i.indrelid = %s::regclass AND i.indisprimary",
                        (f'"{schema}"."{t}"',))
            pk = [r[0] for r in cur.fetchall()]
            name = f"{label}::{schema}.{t}"
            sel = ", ".join(f'"{c}"::text' if ty == "VARCHAR" else f'"{c}"' for c, ty in cols)

            def rows(sel=sel, schema=schema, t=t):
                c2 = pg.cursor()
                c2.execute(f'SELECT {sel} FROM "{schema}"."{t}"')
                while True:
                    chunk = c2.fetchmany(5000)
                    if not chunk:
                        break
                    yield from chunk
            load_rows(con, name, cols, rows)
            if pk:
                _remember_pk(con, name, pk)
            out.append(name)
    return out


# ---------------------------------------------------------------------------------------------
# entry point for files
# ---------------------------------------------------------------------------------------------
def load_file(con: duckdb.DuckDBPyConnection, path: Path, table: str, name: str | None = None) -> list[str]:
    """Load one file into `con`. Single-table formats create `table`; databases create `table::<name>`.

    Returns the table names created. Raises on unreadable files (the caller records it).
    """
    fmt = detect_format(path, name)
    _n, gz = _strip_gz(name or path.name)
    p = ql(str(path))
    if fmt == "csv":
        delim = "\t" if _n.endswith((".tsv", ".tab")) else ("|" if _n.endswith(".psv") else None)
        extra = f", delim = {ql(delim)}" if delim else ""
        comp = ", compression = 'gzip'" if gz else ""
        con.execute(f"CREATE OR REPLACE TABLE {qi(table)} AS SELECT * FROM read_csv({p}, auto_detect = true, "
                    f"sample_size = -1, header = true{extra}{comp})")
        return [table]
    if fmt in ("jsonl", "json"):
        f = "newline_delimited" if fmt == "jsonl" else "auto"
        comp = ", compression = 'gzip'" if gz else ""
        con.execute(f"CREATE OR REPLACE TABLE {qi(table)} AS SELECT * FROM read_json({p}, format = '{f}', "
                    f"sample_size = -1{comp})")
        return [table]
    if fmt == "parquet":
        con.execute(f"CREATE OR REPLACE TABLE {qi(table)} AS SELECT * FROM read_parquet({p})")
        return [table]
    if fmt == "fasta":
        load_rows(con, table, [("accession", "VARCHAR"), ("id", "VARCHAR"), ("description", "VARCHAR"),
                               ("sequence", "VARCHAR")],
                  lambda: read_fasta(path, gz))
        return [table]
    if fmt == "sqlite":
        return load_sqlite(con, path, table)
    if fmt == "duckdb":
        return load_duckdb(con, path, table)
    raise ValueError(f"not a data format datacanary parses: {name or path.name}")
