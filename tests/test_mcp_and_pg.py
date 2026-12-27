"""MCP tool functions, and the Postgres loader against a fake connection."""
import duckdb
import pytest

from datacanary import mcp_server as m
from datacanary.loaders import load_postgres, parse_pg, pg_label
from datacanary.snapshot import _redact


def test_mcp_tools(project, monkeypatch):
    monkeypatch.setenv("DATACANARY_ROOT", str(project))
    s = m.snapshot(targets=["data"])
    assert s["files"] >= 5
    p = project / "data" / "people.csv"
    p.write_text("\n".join(p.read_text().splitlines()[:-2]) + "\n")
    d = m.diff(before=s["snapshot"], report_text="I edited people.csv")
    assert d["verdict"]["status"] == "FAIL"
    assert d["changes"][0]["kind"] == "dropped_rows"
    q = m.query("SELECT count(*) AS n FROM before.main.\"data/people.csv\"")
    assert q["rows"] == [[20]]
    with pytest.raises(ValueError):
        m.query("DELETE FROM before.main.x")
    plan = m.restore(s["snapshot"])
    assert plan["dry_run"] and plan["restore"] == ["data/people.csv"]
    done = m.restore(s["snapshot"], confirm=True)
    assert done["restored"] == ["data/people.csv"]
    assert "datacanary receipt" in m.receipt()
    assert m.list_snapshots()["snapshots"]


def test_mcp_server_builds():
    pytest.importorskip("mcp")
    assert m.build_server() is not None


class FakeCursor:
    def __init__(self, db):
        self.db, self.rows = db, []

    def execute(self, sql, params=None):
        if "information_schema.tables" in sql:
            self.rows = [("public.users",)]
        elif "information_schema.columns" in sql:
            self.rows = [("id", "integer"), ("email", "text"), ("created", "timestamp without time zone")]
        elif "pg_index" in sql:
            self.rows = [("id",)]
        elif sql.startswith("SELECT"):
            self.rows = list(self.db)

    def fetchall(self):
        return self.rows

    def fetchmany(self, n):
        out, self.rows = self.rows[:n], self.rows[n:]
        return out


class FakeConn:
    def __init__(self, db):
        self.db = db

    def cursor(self):
        return FakeCursor(self.db)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_postgres_loader_with_fake_connection():
    import datetime
    rows = [(i, f"u{i}@x.org", datetime.datetime(2026, 1, i)) for i in range(1, 6)]
    con = duckdb.connect()
    names = load_postgres(con, "postgresql://me:secret@db.local/app", connect=lambda dsn: FakeConn(rows))
    assert names == ["postgres:db.local/app::public.users"]
    assert con.execute(f'SELECT count(*) FROM "{names[0]}"').fetchone()[0] == 5
    keys = con.execute("SELECT key_columns FROM _datacanary_keys").fetchone()[0]
    assert keys == ["id"]


def test_pg_url_helpers():
    dsn, tables = parse_pg("postgresql://u:pw@h:5432/db?tables=public.a,b&sslmode=require")
    assert tables == ["public.a", "b"] and "tables" not in dsn and "sslmode=require" in dsn
    assert pg_label("postgresql://u@h/db") == "postgres:h/db"
    assert ":***@" in _redact("postgresql://u:pw@h/db") and "pw" not in _redact("postgresql://u:pw@h/db")


def test_mcp_stdio_roundtrip(project):
    """Start `datacanary mcp` as a real stdio subprocess and call tools through the MCP client."""
    import asyncio
    import json
    import os
    import sys

    mcp = pytest.importorskip("mcp")
    from mcp.client.stdio import stdio_client

    async def go():
        params = mcp.StdioServerParameters(command=sys.executable, args=["-m", "datacanary", "mcp"],
                                           env={**os.environ, "DATACANARY_ROOT": str(project)})
        async with stdio_client(params) as (r, w):
            async with mcp.ClientSession(r, w) as s:
                await s.initialize()
                names = {t.name for t in (await s.list_tools()).tools}
                snap = await s.call_tool("snapshot", {"targets": ["data"]})
                (project / "data" / "events.jsonl").unlink()
                d = await s.call_tool("diff", {"report_text": "nothing changed"})
                return names, snap.content[0].text, d.content[0].text

    names, snap, d = asyncio.run(go())
    assert {"snapshot", "diff", "receipt", "restore", "query", "list_snapshots"} <= names
    assert json.loads(d)["changes"][0]["kind"] == "file_deleted"
