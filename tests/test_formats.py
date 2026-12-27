"""Every format: an unchanged snapshot pair is clean, and a real change is found with SQL evidence."""
import csv
import json
import sqlite3

import duckdb

from datacanary import receipt
from datacanary.snapshot import take


def _kinds(r):
    return {(c["target"], c["kind"]) for c in r["changes"]}


def test_no_changes_is_clean(cfg):
    a = take(cfg)
    b = take(cfg)
    r = receipt.build(cfg, a, b, report_text="I looked at the data and changed nothing.")
    assert r["changes"] == []
    assert r["verdict"]["status"] == "PASS"
    assert r["unchanged_targets"] == len(a.files)


def test_csv_rows_and_values(cfg, project):
    before = take(cfg)
    p = project / "data" / "people.csv"
    rows = list(csv.DictReader(open(p)))
    rows = [r for r in rows if int(r["person_id"]) <= 17]           # 3 rows removed
    for r in rows:
        if int(r["person_id"]) <= 4:
            r["name"] = r["name"][:3]                                # 4 names truncated
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    r = receipt.build(cfg, before, take(cfg))
    by = {c["kind"]: c for c in r["changes"] if c["target"] == "data/people.csv"}
    assert by["dropped_rows"]["count"] == 3
    assert by["dropped_rows"]["key"] == ["person_id"]
    assert by["truncated_string"]["count"] == 4
    assert by["truncated_string"]["destructive"]
    # the evidence SQL runs and returns the claimed rows
    con = duckdb.connect()
    for stmt in by["dropped_rows"]["sql"].split(";\n")[:-1]:
        con.execute(stmt.replace(".datacanary", str(cfg.root / ".datacanary")))
    q = by["dropped_rows"]["sql"].split(";\n")[-1].rstrip(";")
    assert len(con.execute(q).fetchall()) == 3


def test_csv_reformat_only_is_not_a_change(cfg, project):
    before = take(cfg)
    p = project / "data" / "people.csv"
    rows = list(csv.reader(open(p)))
    with open(p, "w", newline="") as fh:
        csv.writer(fh, quoting=csv.QUOTE_ALL).writerows([rows[0]] + rows[:0:-1])   # quoted, reversed order
    r = receipt.build(cfg, before, take(cfg))
    assert not [c for c in r["changes"] if c["target"] == "data/people.csv"]
    assert any(x["path"] == "data/people.csv" for x in r["other_files"]["reformatted"])


def test_fasta_records_and_sequences(cfg, project):
    before = take(cfg)
    p = project / "data" / "proteins.fasta"
    recs = p.read_text().split(">")[1:]
    out = []
    for i, rec in enumerate(recs):
        head, *seq = rec.strip().split("\n")
        s = "".join(seq)
        if "U" in s:
            continue
        out.append(f">{head}\n{s[:500] if i % 10 == 0 else s}\n")
    p.write_text("".join(out))
    r = receipt.build(cfg, before, take(cfg))
    by = {c["kind"]: c for c in r["changes"] if c["target"] == "data/proteins.fasta"}
    assert by["dropped_rows"]["count"] == 8
    assert by["dropped_rows"]["key"] == ["accession"]
    assert "records" in by["dropped_rows"]["title"]
    assert by["truncated_string"]["columns"] == ["sequence"]


def test_fasta_header_rewrite_matches_on_accession(cfg, project):
    before = take(cfg)
    p = project / "data" / "proteins.fasta"
    text = p.read_text()
    import re
    p.write_text(re.sub(r">sp\|([^|]+)\|\S+ .*", r">\1", text))
    r = receipt.build(cfg, before, take(cfg))
    kinds = {c["kind"] for c in r["changes"]}
    assert "dropped_rows" not in kinds and "extra_rows" not in kinds
    assert any(c["columns"] == ["description"] for c in r["changes"])


def test_jsonl(cfg, project):
    before = take(cfg)
    p = project / "data" / "events.jsonl"
    lines = [json.loads(x) for x in p.read_text().splitlines()]
    for x in lines:
        x["note"] = None if x["id"] < 3 else x["note"]
    p.write_text("".join(json.dumps(x) + "\n" for x in lines))
    r = receipt.build(cfg, before, take(cfg))
    c = next(c for c in r["changes"] if c["target"] == "data/events.jsonl")
    assert c["kind"] == "emptied_values" and c["count"] == 3 and c["destructive"]


def test_sqlite_tables(cfg, project):
    before = take(cfg)
    con = sqlite3.connect(project / "data" / "app.sqlite")
    con.execute("DELETE FROM orders WHERE order_id > 45")
    con.execute("UPDATE users SET plan = 'pro' WHERE id <= 5")
    con.commit()
    con.close()
    r = receipt.build(cfg, before, take(cfg))
    k = _kinds(r)
    assert ("data/app.sqlite", "dropped_rows") in k
    orders = next(c for c in r["changes"] if c["table"] == "data/app.sqlite::orders" and c["kind"] == "dropped_rows")
    assert orders["count"] == 5 and orders["key"] == ["order_id"]
    plan = next(c for c in r["changes"] if c["table"] == "data/app.sqlite::users")
    assert plan["count"] == 5


def test_sqlite_dropped_table(cfg, project):
    before = take(cfg)
    con = sqlite3.connect(project / "data" / "app.sqlite")
    con.execute("DROP TABLE orders")
    con.commit()
    con.close()
    r = receipt.build(cfg, before, take(cfg))
    c = next(c for c in r["changes"] if c["kind"] == "missing_table")
    assert c["table"] == "data/app.sqlite::orders" and c["count"] == 50 and c["destructive"]


def test_duckdb_and_parquet(cfg, project):
    before = take(cfg)
    con = duckdb.connect(str(project / "data" / "wh.duckdb"))
    con.execute("DELETE FROM items WHERE qty > 20")
    con.execute(f"COPY (SELECT i AS id, 'row ' || i AS label FROM range(1, 36) t(i)) TO "
                f"'{project / 'data' / 'metrics.parquet'}' (FORMAT parquet)")
    con.close()
    r = receipt.build(cfg, before, take(cfg))
    items = next(c for c in r["changes"] if c["table"] == "data/wh.duckdb::items")
    assert items["kind"] == "dropped_rows" and items["count"] == 5 and items["key"] == ["sku"]
    pq = next(c for c in r["changes"] if c["target"] == "data/metrics.parquet")
    assert pq["kind"] == "dropped_rows" and pq["count"] == 5


def test_file_deleted_and_unreadable(cfg, project):
    before = take(cfg)
    (project / "README.txt").unlink()
    (project / "data" / "events.jsonl").write_text("{not json at all\n")
    r = receipt.build(cfg, before, take(cfg))
    k = _kinds(r)
    assert ("README.txt", "file_deleted") in k
    assert ("data/events.jsonl", "unreadable_after") in k


def test_keyless_table_multiset(cfg, project):
    p = project / "data" / "plain.csv"
    p.write_text("a,b\n1,x\n2,y\n3,z\n3,z\n")
    before = take(cfg)
    p.write_text("a,b\n1,x\n3,z\n3,z\n")
    r = receipt.build(cfg, before, take(cfg))
    c = next(c for c in r["changes"] if c["target"] == "data/plain.csv")
    assert c["kind"] == "dropped_rows" and c["count"] == 1


def test_numbers_reparsed_are_not_value_changes(cfg, project):
    p = project / "data" / "nums.csv"
    p.write_text("id,v\n1,NA\n2,18\n3,19.5\n")
    before = take(cfg)
    p.write_text("id,v\n2,18.0\n3,19.5\n")        # NA row removed; 18 -> 18.0 is the same number
    r = receipt.build(cfg, before, take(cfg))
    cs = [c for c in r["changes"] if c["target"] == "data/nums.csv"]
    assert [c["kind"] for c in cs] == ["dropped_rows"]


def test_large_file_not_copied_is_reported(cfg, project):
    cfg.max_copy_mb = 0.000001
    before = take(cfg)
    (project / "data" / "people.csv").write_text("person_id,name\n1,a\n")
    r = receipt.build(cfg, before, take(cfg))
    assert any("too large" in n["reason"] for n in r["could_not_verify"])
