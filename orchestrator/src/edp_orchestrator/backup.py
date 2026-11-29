"""Back up and restore a console data folder (plan Phase 6 "Hardening": backup and restore drill; AC-P6-08).

The data folder (``--data-dir`` of ``edp_orchestrator.server``) holds everything a run leaves behind:

- SQLite databases: ``checkpoints.sqlite`` (the orchestrator's run state), ``catalogue.sqlite`` (artifact
  registry and lineage), ``knowledge_graph.sqlite`` (block 3), ``gateway/usage.sqlite`` (model calls), and
  any other file that starts with the SQLite header. They are copied with the ``sqlite3`` backup API, so a
  database in WAL mode is copied with the changes still in its ``-wal`` file. The ``-wal``, ``-shm`` and
  ``-journal`` files themselves are not copied.
- Every other file as it is: the Data Fabric (``fabric/``: uploads, block outputs, commits),
  ``console_runs.jsonl`` (the console's run list), and anything else in the folder.

The archive is a zip with a manifest (``edp-backup.json``): each file's path, size, SHA-256 and copy method.
``restore`` checks every hash, refuses a path that would land outside the target folder, refuses a target
folder that is not empty, extracts into a staging folder and only then moves it into place, and runs
``PRAGMA integrity_check`` on every restored database. Each member is streamed with a cap: its size in the
zip header must equal the manifest's, the copy stops as soon as it passes that size, and the manifest's
total must fit in the free space next to the target folder, so a member that decompresses to more than
the manifest says (a zip bomb) cannot fill the disk.

Trust: restore only archives this tool made, kept where only the operator can write them. The manifest's
hashes are stored in the same archive, so they detect damage, not tampering: whoever can write the archive
can write matching hashes. ``checkpoints.sqlite`` is deserialised by LangGraph when the console reads a
run's state, and its serializer can import and call what the data names, so a crafted archive can run code
as the operator. An authenticated manifest (a signature or MAC) needs a key decision and is a follow-up
(docs/security/r1-security-review.md finding 11; docs/runbooks/console.md).

Consistency: each database is a consistent snapshot, but the folder as a whole is not one snapshot. Back
up when no run is in progress (the console's runs list shows none running), or stop the server first
(docs/runbooks/console.md).

Usage::

    uv run python -m edp_orchestrator.backup backup  --data-dir var/console --out backups/console.zip
    uv run python -m edp_orchestrator.backup verify  --archive backups/console.zip
    uv run python -m edp_orchestrator.backup restore --archive backups/console.zip --data-dir var/restored
"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel

FORMAT = "edp-data-backup-1"
MANIFEST = "edp-backup.json"
SQLITE_MAGIC = b"SQLite format 3\x00"
SIDE_FILES = ("-wal", "-shm", "-journal")  # their content reaches the archive through the backup API


class BackupError(RuntimeError):
    pass


class FileEntry(BaseModel):
    path: str  # POSIX path relative to the data folder
    bytes: int
    sha256: str
    method: Literal["sqlite-backup", "copy"]


class Manifest(BaseModel):
    format: str = FORMAT
    created: str
    source: str  # the data folder's name only; never a full local path
    files: list[FileEntry]
    skipped: list[str] = []  # SQLite side files, covered by the backup API copy

    @property
    def total_bytes(self) -> int:
        return sum(f.bytes for f in self.files)


class RestoreResult(BaseModel):
    manifest: Manifest
    data_dir: str
    integrity: dict[str, str]  # database path -> PRAGMA integrity_check result


def is_sqlite(path: Path) -> bool:
    with path.open("rb") as f:
        return f.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_database(src: Path, dst: Path) -> None:
    """Copy a SQLite database, including what is still in its WAL file, with the backup API.

    The source is opened read-only, so the backup never writes to the live data folder."""
    try:
        source = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.OperationalError:
        source = sqlite3.connect(src)
    target = sqlite3.connect(dst)
    try:
        with target:
            source.backup(target)
    finally:
        target.close()
        source.close()


def _side_file(path: Path) -> bool:
    return any(path.name.endswith(s) and path.with_name(path.name[: -len(s)]).is_file() for s in SIDE_FILES)


def backup(data_dir: Path, out: Path) -> Manifest:
    """Write ``data_dir`` to the zip archive ``out``; returns the manifest written into it."""
    if not data_dir.is_dir():
        raise BackupError(f"no data folder at {data_dir}")
    out = out.resolve()
    files: list[FileEntry] = []
    skipped: list[str] = []
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_name(out.name + ".partial")
    with (
        tempfile.TemporaryDirectory(prefix="edp-backup-") as tmp,
        zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED) as zf,
    ):
        for path in sorted(p for p in data_dir.rglob("*") if p.is_file()):
            if path.resolve() in (out, partial.resolve()):
                continue
            rel = path.relative_to(data_dir).as_posix()
            if _side_file(path):
                skipped.append(rel)
                continue
            if is_sqlite(path):
                copy = Path(tmp) / f"db-{len(files)}.sqlite"
                _copy_database(path, copy)
                method: Literal["sqlite-backup", "copy"] = "sqlite-backup"
            else:
                copy, method = path, "copy"
            zf.write(copy, rel)
            files.append(FileEntry(path=rel, bytes=copy.stat().st_size, sha256=_sha256(copy), method=method))
        manifest = Manifest(
            created=datetime.now(UTC).isoformat(),
            source=data_dir.resolve().name,
            files=files,
            skipped=skipped,
        )
        zf.writestr(MANIFEST, manifest.model_dump_json(indent=2))
    os.replace(partial, out)
    return manifest


def _safe_target(root: Path, rel: str) -> Path:
    """Where an archive member goes; refuses absolute paths, drive letters and ``..`` (zip slip)."""
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts or "\\" in rel or ":" in rel or not pure.parts:
        raise BackupError(f"archive path not allowed: {rel!r}")
    target = root.joinpath(*pure.parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise BackupError(f"archive path escapes the target folder: {rel!r}")
    return target


def read_manifest(zf: zipfile.ZipFile) -> Manifest:
    names = zf.namelist()
    if len(names) != len(set(names)):
        raise BackupError("archive holds the same path twice")
    try:
        manifest = Manifest.model_validate_json(zf.read(MANIFEST))
    except KeyError as exc:
        raise BackupError(f"not an EDP data backup: no {MANIFEST}") from exc
    if manifest.format != FORMAT:
        raise BackupError(f"unknown backup format {manifest.format!r}; expected {FORMAT!r}")
    listed = [f.path for f in manifest.files]
    if len(listed) != len(set(listed)):
        raise BackupError("manifest lists the same path twice")
    extra = sorted(set(names) - set(listed) - {MANIFEST})
    if extra:
        raise BackupError(f"archive holds files the manifest does not list: {extra[:5]}")
    for entry in manifest.files:
        try:
            info = zf.getinfo(entry.path)
        except KeyError as exc:
            raise BackupError(f"{entry.path}: listed in the manifest but not in the archive") from exc
        if entry.bytes < 0 or info.file_size != entry.bytes:
            raise BackupError(f"{entry.path}: size in the archive does not match the manifest")
    return manifest


def _copy_member(zf: zipfile.ZipFile, entry: FileEntry, dst: Path | None) -> None:
    """Stream one member, at most ``entry.bytes`` + 1 bytes, checking size and SHA-256 against the manifest.

    ``dst`` None only hashes (verify). The copy stops as soon as the member passes the manifest's size, so a
    member that decompresses to more than its header says never reaches the disk in full."""
    h = hashlib.sha256()
    size = 0
    with zf.open(entry.path) as src, dst.open("wb") if dst else open(os.devnull, "wb") as out:
        while chunk := src.read(min(1 << 20, entry.bytes + 1 - size)):
            size += len(chunk)
            if size > entry.bytes:
                raise BackupError(f"{entry.path}: content does not match the manifest (larger than listed)")
            h.update(chunk)
            out.write(chunk)
    if size != entry.bytes or h.hexdigest() != entry.sha256:
        raise BackupError(f"{entry.path}: content does not match the manifest")


def verify(archive: Path) -> Manifest:
    """Check every file in the archive against the manifest's size and SHA-256, without extracting."""
    with zipfile.ZipFile(archive) as zf:
        manifest = read_manifest(zf)
        for entry in manifest.files:
            _safe_target(Path("."), entry.path)
            _copy_member(zf, entry, None)
    return manifest


def restore(archive: Path, data_dir: Path) -> RestoreResult:
    """Restore ``archive`` into ``data_dir``, which must not exist or must be empty.

    Only for archives from a trusted source (this tool, kept where only the operator can write): the
    restored ``checkpoints.sqlite`` is deserialised when the console reads it (module docstring)."""
    if data_dir.exists() and (not data_dir.is_dir() or any(data_dir.iterdir())):
        raise BackupError(f"{data_dir} is not empty; restore only into a new or empty folder")
    data_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{data_dir.name}.restoring-", dir=data_dir.parent))
    try:
        with zipfile.ZipFile(archive) as zf:
            manifest = read_manifest(zf)
            targets = [_safe_target(staging, entry.path) for entry in manifest.files]  # all, before any write
            free = shutil.disk_usage(staging).free
            if manifest.total_bytes > free:
                raise BackupError(
                    f"archive needs {manifest.total_bytes} bytes; {free} free next to {data_dir}"
                )
            for entry, target in zip(manifest.files, targets, strict=True):
                target.parent.mkdir(parents=True, exist_ok=True)
                _copy_member(zf, entry, target)
        integrity: dict[str, str] = {}
        for entry in manifest.files:
            if entry.method == "sqlite-backup":
                db = sqlite3.connect(_safe_target(staging, entry.path))
                try:
                    integrity[entry.path] = str(db.execute("PRAGMA integrity_check").fetchone()[0])
                finally:
                    db.close()
        bad = {p: r for p, r in integrity.items() if r != "ok"}
        if bad:
            raise BackupError(f"restored databases failed the integrity check: {bad}")
        if data_dir.exists():
            data_dir.rmdir()  # empty, checked above
        os.replace(staging, data_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return RestoreResult(manifest=manifest, data_dir=str(data_dir), integrity=integrity)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m edp_orchestrator.backup", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup", help="write a data folder to a zip archive")
    b.add_argument("--data-dir", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    v = sub.add_parser("verify", help="check an archive against its manifest")
    v.add_argument("--archive", type=Path, required=True)
    r = sub.add_parser("restore", help="restore an archive into a new or empty data folder")
    r.add_argument("--archive", type=Path, required=True)
    r.add_argument("--data-dir", type=Path, required=True)
    args = ap.parse_args(argv)
    started = time.perf_counter()
    try:
        if args.command == "backup":
            m = backup(args.data_dir, args.out)
            summary: dict = {"archive": str(args.out), "files": len(m.files), "bytes": m.total_bytes}
            summary["databases"] = [f.path for f in m.files if f.method == "sqlite-backup"]
            summary["skipped"] = m.skipped
        elif args.command == "verify":
            m = verify(args.archive)
            summary = {
                "archive": str(args.archive),
                "files": len(m.files),
                "bytes": m.total_bytes,
                "ok": True,
            }
        else:
            res = restore(args.archive, args.data_dir)
            summary = {"data_dir": res.data_dir, "files": len(res.manifest.files), "integrity": res.integrity}
    except (BackupError, zipfile.BadZipFile, sqlite3.Error, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    summary["seconds"] = round(time.perf_counter() - started, 3)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
