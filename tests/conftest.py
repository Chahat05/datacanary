import csv
import json
import shutil
import sqlite3
from pathlib import Path

import duckdb
import pytest

from datacanary.config import load as load_config

ROOT = Path(__file__).resolve().parents[1]
FASTA = ROOT / "src" / "datacanary" / "demo_data" / "proteins.fasta"


@pytest.fixture
def project(tmp_path):
    """A small project with one file of every supported format."""
    d = tmp_path / "proj"
    (d / "data").mkdir(parents=True)
    shutil.copyfile(FASTA, d / "data" / "proteins.fasta")
    with open(d / "data" / "people.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["person_id", "name", "city", "score"])
        for i in range(1, 21):
            w.writerow([i, f"name{i}", "Austin" if i % 2 else "Boston", f"{i * 1.5:.1f}"])
    with open(d / "data" / "events.jsonl", "w") as fh:
        for i in range(10):
            fh.write(json.dumps({"id": i, "kind": "click" if i % 3 else "view", "note": f"event number {i}"}) + "\n")
    con = sqlite3.connect(d / "data" / "app.sqlite")
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT, plan TEXT)")
    con.executemany("INSERT INTO users VALUES (?, ?, ?)", [(i, f"u{i}@example.com", "free") for i in range(1, 31)])
    con.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, user_id INTEGER, total REAL)")
    con.executemany("INSERT INTO orders VALUES (?, ?, ?)", [(i, i % 30 + 1, i * 2.5) for i in range(1, 51)])
    con.commit()
    con.close()
    dk = duckdb.connect(str(d / "data" / "wh.duckdb"))
    dk.execute("CREATE TABLE items (sku VARCHAR PRIMARY KEY, qty INTEGER)")
    dk.execute("INSERT INTO items SELECT 'sku' || i, i FROM range(1, 26) t(i)")
    dk.execute(f"COPY (SELECT i AS id, 'row ' || i AS label FROM range(1, 41) t(i)) TO "
               f"'{d / 'data' / 'metrics.parquet'}' (FORMAT parquet)")
    dk.close()
    (d / "README.txt").write_text("not data\n")
    return d


@pytest.fixture
def cfg(project):
    return load_config(project, targets=["."])
