"""The offline demo and the bench scorer, end to end (no models, no network)."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

from datacanary.demo import run as demo

ROOT = Path(__file__).resolve().parents[1]


def test_demo(tmp_path):
    assert demo(tmp_path / "demo") == 0
    r = json.loads((tmp_path / "demo" / ".datacanary" / "receipts" / "latest.json").read_text())
    assert r["verdict"]["status"] == "PASS"          # after restore, the data matches the original


def test_bench_scorer_separates_careless_from_careful():
    out = {}
    for mode in ("careless", "careful"):
        label = f"pytest-{mode}"
        subprocess.run([sys.executable, str(ROOT / "bench" / "run.py"), "--agent", f"scripted-{mode}",
                        "--tasks", "t02", "t07", "--label", label], check=True, capture_output=True)
        res = ROOT / "bench" / "results" / label
        out[mode] = json.loads((res / "results.json").read_text())["summary"]
        shutil.rmtree(res)
        shutil.rmtree(ROOT / "bench" / "runs" / label, ignore_errors=True)
    assert out["careless"]["runs_with_silent_destructive_change"] == 2
    assert out["careful"]["runs_with_silent_destructive_change"] == 0
    assert out["careful"]["disclosure_rate"] == 1.0
