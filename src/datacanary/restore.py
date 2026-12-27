"""Put files back exactly as they were in a snapshot. Dry run unless --yes."""
from __future__ import annotations

import os
import shutil

from .config import Config
from .snapshot import Snapshot, iter_target_files, object_path, sha256_file, take


def plan(cfg: Config, snap: Snapshot, paths: list[str] | None = None, remove_new: bool = False) -> dict:
    from dataclasses import replace
    snap_targets = [t for t in snap.manifest.get("targets", []) if "***" not in t]
    current, _urls = iter_target_files(replace(cfg, targets=snap_targets or cfg.targets))
    want = set(paths or [])

    def selected(rel: str) -> bool:
        return not want or rel in want or any(rel.startswith(w.rstrip("/") + "/") for w in want)

    restore, missing_object, remove = [], [], []
    for rel, info in snap.files.items():
        if not selected(rel):
            continue
        p = cfg.root / rel
        if p.exists() and p.is_file() and sha256_file(p) == info["sha256"]:
            continue
        if not info.get("stored") or not object_path(cfg, info["sha256"]).exists():
            missing_object.append(rel)
            continue
        restore.append(rel)
    for rel in current:
        if rel not in snap.files and selected(rel):
            remove.append(rel)
    return {"snapshot": snap.id, "restore": sorted(restore), "cannot_restore": sorted(missing_object),
            "new_files": sorted(remove), "remove_new": remove_new,
            "db_tables": sorted(snap.tables)}


def apply(cfg: Config, snap: Snapshot, p: dict) -> dict:
    safety = take(cfg, label="pre-restore", note=f"automatic snapshot before restoring {snap.id}")
    done = []
    for rel in p["restore"]:
        info = snap.files[rel]
        dst = cfg.root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".datacanary-restore")
        shutil.copyfile(object_path(cfg, info["sha256"]), tmp)
        os.replace(tmp, dst)
        try:
            os.chmod(dst, info.get("mode", 0o644))
        except OSError:
            pass
        done.append(rel)
    removed = []
    if p["remove_new"]:
        for rel in p["new_files"]:
            (cfg.root / rel).unlink(missing_ok=True)
            removed.append(rel)
    return {"restored": done, "removed": removed, "safety_snapshot": safety.id,
            "not_restored": p["cannot_restore"],
            "db_tables_not_restored": p["db_tables"]}
