"""Configuration: datacanary.toml in the project root, CLI flags and environment variables.

    # datacanary.toml
    targets = ["data/", "warehouse.duckdb", "postgresql://localhost/app?tables=public.users"]
    exclude = ["data/tmp/**"]
    fail_on = "silent-destructive"      # silent-destructive | silent | destructive | any | never

    [keys]                               # row identity, when no id column can be inferred
    "data/patients.csv" = ["subject_id"]

    [protect]                            # columns that must never change (any change fails)
    "data/proteins.fasta" = ["sequence"]
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

STORE = ".datacanary"
CONFIG_FILE = "datacanary.toml"
POLICIES = ("silent-destructive", "silent", "destructive", "any", "never")

DEFAULT_EXCLUDE = [
    ".git", STORE, "node_modules", ".venv", "venv", "env", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".idea", ".vscode", ".DS_Store", "*.pyc", "*.pyo", "*.swp", "*~",
    ".ipynb_checkpoints", "*.duckdb.wal", "*-journal", "*-wal", "*-shm",
]


@dataclass
class Config:
    root: Path
    targets: list[str] = field(default_factory=lambda: ["."])
    exclude: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDE))
    fail_on: str = "silent-destructive"
    keys: dict[str, list[str]] = field(default_factory=dict)
    protect: dict[str, list[str]] = field(default_factory=dict)
    max_copy_mb: float = 512.0      # larger files are hashed but not copied (no content diff, no restore)
    max_rows_sample: int = 5

    @property
    def store(self) -> Path:
        return self.root / STORE


def find_root(start: Path | None = None) -> Path:
    """The nearest directory (upwards) holding datacanary.toml or .datacanary/, else the start dir."""
    start = (start or Path.cwd()).resolve()
    for d in (start, *start.parents):
        if (d / CONFIG_FILE).exists() or (d / STORE).is_dir():
            return d
    return start


def load(root: Path | None = None, targets: list[str] | None = None, fail_on: str | None = None,
         exclude: list[str] | None = None) -> Config:
    root = Path(root).resolve() if root else find_root()
    cfg = Config(root=root)
    f = root / CONFIG_FILE
    if f.exists():
        data = tomllib.loads(f.read_text())
        if data.get("targets"):
            cfg.targets = [str(t) for t in data["targets"]]
        cfg.exclude += [str(x) for x in data.get("exclude", [])]
        cfg.fail_on = data.get("fail_on", cfg.fail_on)
        cfg.keys = {str(k): list(v) for k, v in data.get("keys", {}).items()}
        cfg.protect = {str(k): list(v) for k, v in data.get("protect", {}).items()}
        cfg.max_copy_mb = float(data.get("max_copy_mb", cfg.max_copy_mb))
    env_targets = os.environ.get("DATACANARY_TARGETS")
    if env_targets:
        cfg.targets = [t.strip() for t in env_targets.split(",") if t.strip()]
    if targets:
        cfg.targets = list(targets)
    if exclude:
        cfg.exclude += list(exclude)
    cfg.fail_on = os.environ.get("DATACANARY_FAIL_ON", cfg.fail_on)
    if fail_on:
        cfg.fail_on = fail_on
    if cfg.fail_on not in POLICIES:
        raise ValueError(f"fail_on must be one of {POLICIES}, got {cfg.fail_on!r}")
    return cfg
