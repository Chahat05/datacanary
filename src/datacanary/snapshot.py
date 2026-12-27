"""Snapshots: a manifest of every tracked file (sha256, size) plus a content-addressed copy of it.

Layout under <root>/.datacanary/ (never leaves the machine, git-ignored by default):

    objects/ab/cdef...          file contents, stored once per distinct sha256
    snapshots/<id>/manifest.json
    snapshots/<id>/tables.duckdb   only for database URLs (Postgres), copied at snapshot time
    diffs/<before>__<after>/    tables parsed from both versions, used by receipts' SQL
    receipts/<id>.md|.json
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

import duckdb

from . import __version__
from .config import Config
from .engine.workspace import qi
from .loaders import detect_format, load_postgres

PG_PREFIXES = ("postgres://", "postgresql://")


@dataclass
class Snapshot:
    id: str
    path: Path
    manifest: dict

    @property
    def files(self) -> dict:
        return self.manifest["files"]

    @property
    def tables(self) -> dict:
        return self.manifest.get("db_tables", {})


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def object_path(cfg: Config, sha: str) -> Path:
    return cfg.store / "objects" / sha[:2] / sha[2:]


def ensure_store(cfg: Config) -> None:
    (cfg.store / "objects").mkdir(parents=True, exist_ok=True)
    (cfg.store / "snapshots").mkdir(parents=True, exist_ok=True)
    gi = cfg.store / ".gitignore"
    if not gi.exists():
        gi.write_text("# datacanary snapshots stay local\n*\n")


def _excluded(rel: str, name: str, patterns: list[str]) -> bool:
    for pat in patterns:
        if name == pat or fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel, pat) or rel == pat \
                or rel.startswith(pat.rstrip("/") + "/"):
            return True
    return False


def iter_target_files(cfg: Config) -> tuple[list[str], list[str]]:
    """Expand targets into (relative file paths, database URLs)."""
    files: set[str] = set()
    urls: list[str] = []
    root = cfg.root
    for t in cfg.targets:
        if t.startswith(PG_PREFIXES):
            urls.append(t)
            continue
        if any(ch in t for ch in "*?["):
            paths = [p for p in root.glob(t)]
        else:
            p = (root / t)
            paths = [p] if p.exists() else []
        for p in paths:
            p = p.resolve()
            try:
                rel_base = p.relative_to(root)
            except ValueError:
                raise ValueError(f"target {t} is outside the project root {root}") from None
            if p.is_file():
                rel = rel_base.as_posix()
                if not _excluded(rel, p.name, cfg.exclude):
                    files.add(rel)
            elif p.is_dir():
                for dirpath, dirnames, filenames in os.walk(p):
                    drel = Path(dirpath).relative_to(root).as_posix()
                    drel = "" if drel == "." else drel
                    dirnames[:] = sorted(d for d in dirnames
                                         if not _excluded(f"{drel}/{d}".lstrip("/"), d, cfg.exclude))
                    for fn in filenames:
                        rel = f"{drel}/{fn}".lstrip("/")
                        fp = Path(dirpath) / fn
                        if fp.is_symlink() or not fp.is_file():
                            continue
                        if not _excluded(rel, fn, cfg.exclude):
                            files.add(rel)
    return sorted(files), urls


def _new_id(label: str | None) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(2)}" + (f"-{label}" if label else "")


def take(cfg: Config, label: str | None = None, note: str | None = None) -> Snapshot:
    """Snapshot every target. Files are hashed and copied into the object store (deduplicated)."""
    ensure_store(cfg)
    sid = _new_id(label)
    sdir = cfg.store / "snapshots" / sid
    sdir.mkdir(parents=True)
    rels, urls = iter_target_files(cfg)
    files, errors = {}, []
    limit = int(cfg.max_copy_mb * 1024 * 1024)
    for rel in rels:
        p = cfg.root / rel
        try:
            st = p.stat()
            sha = sha256_file(p)
        except OSError as e:
            errors.append({"target": rel, "error": f"could not read: {e}"})
            continue
        stored = st.st_size <= limit
        if stored:
            op = object_path(cfg, sha)
            if not op.exists():
                op.parent.mkdir(parents=True, exist_ok=True)
                tmp = op.with_suffix(".tmp" + secrets.token_hex(3))
                shutil.copyfile(p, tmp)
                if sha256_file(tmp) != sha:   # the file changed while we copied it
                    tmp.unlink()
                    stored = False
                    errors.append({"target": rel, "error": "file changed while it was being copied"})
                else:
                    os.replace(tmp, op)
        fmt = detect_format(p)
        files[rel] = {"sha256": sha, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "format": fmt,
                      "stored": stored, "mode": st.st_mode & 0o777}
    db_tables = {}
    if urls:
        con = duckdb.connect(str(sdir / "tables.duckdb"))
        try:
            for url in urls:
                try:
                    for name in load_postgres(con, url):
                        n, fp = con.execute(f"SELECT count(*), CAST(coalesce(sum(hash(CAST(t AS VARCHAR))"
                                            f"::HUGEINT), 0) AS VARCHAR) FROM {qi(name)} t").fetchone()
                        db_tables[name] = {"source": _redact(url), "rows": n, "fingerprint": fp}
                except Exception as e:  # noqa: BLE001 - recorded, snapshot continues
                    errors.append({"target": _redact(url), "error": str(e)})
        finally:
            con.close()
    manifest = {"tool": "datacanary", "version": __version__, "id": sid, "created": time.time(),
                "created_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "root": str(cfg.root),
                "targets": [_redact(t) for t in cfg.targets], "note": note, "files": files,
                "db_tables": db_tables, "db_urls": urls and [_redact(u) for u in urls], "errors": errors}
    (sdir / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return Snapshot(sid, sdir, manifest)


def _redact(spec: str) -> str:
    """Drop passwords from database URLs before writing them anywhere."""
    if spec.startswith(PG_PREFIXES) and "@" in spec:
        from urllib.parse import urlparse
        u = urlparse(spec)
        if u.password:
            return spec.replace(f":{u.password}@", ":***@")
    return spec


def list_snapshots(cfg: Config) -> list[Snapshot]:
    d = cfg.store / "snapshots"
    if not d.is_dir():
        return []
    out = []
    for s in d.iterdir():
        m = s / "manifest.json"
        if m.exists():
            out.append(Snapshot(s.name, s, json.loads(m.read_text())))
    return sorted(out, key=lambda s: (s.manifest.get("created", 0), s.id))


def load_snapshot(cfg: Config, ref: str) -> Snapshot:
    """Resolve an id, a unique id prefix/suffix, 'latest' or 'latest~N'."""
    snaps = list_snapshots(cfg)
    if not snaps:
        raise LookupError("no snapshots yet: run `datacanary snapshot` first")
    if ref.startswith("latest"):
        n = int(ref.split("~", 1)[1]) if "~" in ref else 0
        if n >= len(snaps):
            raise LookupError(f"only {len(snaps)} snapshots exist")
        return snaps[-1 - n]
    exact = [s for s in snaps if s.id == ref]
    if exact:
        return exact[0]
    hits = [s for s in snaps if s.id.startswith(ref) or s.id.endswith(ref)]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise LookupError(f"no snapshot matches {ref!r}")
    raise LookupError(f"{ref!r} matches {len(hits)} snapshots; use a longer id")


def same_targets(cfg: Config, snap: Snapshot) -> Config:
    """A config that tracks what `snap` tracked (so a diff compares like with like).

    Database URLs keep the configured spelling, since the manifest only holds redacted URLs."""
    from dataclasses import replace
    t = snap.manifest.get("targets") or []
    files = [x for x in t if not x.startswith(PG_PREFIXES)]
    urls = [x for x in cfg.targets if x.startswith(PG_PREFIXES)]
    return replace(cfg, targets=files + urls) if t else cfg


def _tree_size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def gc(cfg: Config, keep: int = 20, apply: bool = False) -> dict:
    """Delete all but the newest `keep` snapshots, their parsed diffs and run logs, and unreferenced objects.

    The snapshots named by the latest receipt are always kept, so `datacanary restore` keeps working.
    Receipts are small and are never deleted. Dry run unless apply=True.
    """
    snaps = list_snapshots(cfg)
    keep_ids = {s.id for s in snaps[-keep:]} if keep > 0 else set()
    latest = cfg.store / "receipts" / "latest.json"
    if latest.exists():
        try:
            r = json.loads(latest.read_text())
            keep_ids |= {x for x in (r.get("before"), r.get("after")) if x}
        except (json.JSONDecodeError, OSError):
            pass
    drop = [s for s in snaps if s.id not in keep_ids]
    drop_ids = {s.id for s in drop}
    paths: list[Path] = [s.path for s in drop]
    for sub in ("diffs", "runs"):
        d = cfg.store / sub
        if d.is_dir():
            for x in d.iterdir():
                parts = set(x.name.split("__")) | {x.name}
                if parts & drop_ids:
                    paths.append(x)
    referenced = {f["sha256"] for s in snaps if s.id in keep_ids for f in s.files.values()}
    od = cfg.store / "objects"
    if od.is_dir():
        for o in od.glob("*/*"):
            if o.is_file() and o.parent.name + o.name not in referenced:
                paths.append(o)
    freed = sum(_tree_size(p) for p in paths if p.exists())
    if apply:
        for p in paths:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.exists():
                p.unlink()
        for sub in od.glob("*") if od.is_dir() else []:
            if sub.is_dir() and not any(sub.iterdir()):
                sub.rmdir()
    return {"snapshots_total": len(snaps), "snapshots_removed": sorted(drop_ids),
            "snapshots_kept": len(snaps) - len(drop_ids), "paths_removed": len(paths), "bytes_freed": freed,
            "applied": apply}
