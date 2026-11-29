"""Backup and restore drill (plan Phase 6 "Hardening"; AC-P6-08): a data folder with runs is backed up,
restored into a new folder, and a new Console on the restored folder lists the same runs and serves the
same bytes."""

import json
import shutil
import sqlite3
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from edp_contracts import Artifact
from edp_eval.synth import write_set
from edp_orchestrator import backup as bk
from edp_orchestrator.server import Console, create_app


def wait(client: TestClient, run_id: str) -> dict:
    for _ in range(600):
        view = client.get(f"/api/runs/{run_id}").json()
        if not view["running"]:
            return view
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_wal_changes_reach_the_archive(tmp_path):
    # A database in WAL mode with its changes still in the -wal file (checkpointing turned off and the
    # connection left open, as with a running server). A plain file copy misses them; the backup does not.
    data = tmp_path / "data"
    data.mkdir()
    live = sqlite3.connect(data / "w.sqlite")
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("PRAGMA wal_autocheckpoint=0")
    live.execute("CREATE TABLE t (x INTEGER)")
    with live:
        live.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(100)])
    assert (data / "w.sqlite-wal").stat().st_size > 0
    plain = tmp_path / "plain.sqlite"
    shutil.copyfile(data / "w.sqlite", plain)
    with pytest.raises(sqlite3.OperationalError):  # the table itself is still only in the WAL
        sqlite3.connect(plain).execute("SELECT count(*) FROM t").fetchone()

    manifest = bk.backup(data, tmp_path / "b.zip")
    live.close()
    assert [f.method for f in manifest.files] == ["sqlite-backup"]
    assert manifest.skipped == ["w.sqlite-wal"] or set(manifest.skipped) == {"w.sqlite-wal", "w.sqlite-shm"}
    res = bk.restore(tmp_path / "b.zip", tmp_path / "restored")
    assert res.integrity == {"w.sqlite": "ok"}
    restored = sqlite3.connect(tmp_path / "restored" / "w.sqlite")
    assert restored.execute("SELECT count(*) FROM t").fetchone()[0] == 100
    restored.close()


def test_console_runs_survive_backup_and_restore(tmp_path):
    golden = tmp_path / "golden"
    write_set(golden, 2, seed=6, uri_prefix="s3://edp-fabric/golden")
    console = Console(tmp_path / "data", golden)
    c = TestClient(create_app(console))
    names = c.get("/api/samples").json()
    run_ids = [c.post("/api/runs/sample", params={"name": n}).json()["run_id"] for n in names]
    views = {r: wait(c, r) for r in run_ids}
    assert all(v["status"]["state"] == "completed" for v in views.values())
    # A report document for the first run, written and registered the way block 8 does, so the restored
    # console has a report to serve (real block 8 needs a domain pack run with CalculiX).
    doc = b"PK\x03\x04 report bytes for the drill"
    uri = console.fabric.write(run_ids[0], "b8_report", "report.docx", doc)
    console.catalogue.register(
        run_ids[0], "b8_report", "test", Artifact(kind="docx", uri=uri, schema_version="file", sources=[])
    )

    # Back up while the console is still open (its SQLite connections stay open).
    assert bk.main(["backup", "--data-dir", str(tmp_path / "data"), "--out", str(tmp_path / "b.zip")]) == 0
    assert bk.main(["verify", "--archive", str(tmp_path / "b.zip")]) == 0
    assert bk.main(["restore", "--archive", str(tmp_path / "b.zip"), "--data-dir", str(tmp_path / "r")]) == 0
    with zipfile.ZipFile(tmp_path / "b.zip") as zf:
        manifest = bk.read_manifest(zf)
    methods = {f.path: f.method for f in manifest.files}
    assert methods["checkpoints.sqlite"] == methods["catalogue.sqlite"] == "sqlite-backup"
    assert methods["console_runs.jsonl"] == "copy"
    assert any(p.startswith("fabric/") for p in methods)
    assert not any(p.endswith(("-wal", "-shm")) for p in methods)

    restored = Console(tmp_path / "r", golden)
    c2 = TestClient(create_app(restored))
    before = {r["run_id"]: r for r in c.get("/api/runs").json()}
    after = {r["run_id"]: r for r in c2.get("/api/runs").json()}
    assert after == before
    for run_id in run_ids:
        v1, v2 = views[run_id], c2.get(f"/api/runs/{run_id}").json()
        assert v2["status"]["results"] == v1["status"]["results"]
        assert v2["artifacts"] == c.get(f"/api/runs/{run_id}").json()["artifacts"]
        stored = [a["uri"] for a in v2["artifacts"] if a["uri"].startswith("fabric://")]
        stored.append(v2["upload"]["uri"])
        for uri in stored:
            assert restored.fabric.read(uri) == console.fabric.read(uri)
            served, original = (x.get("/api/artifact", params={"uri": uri}) for x in (c2, c))
            assert (served.status_code, served.content) == (original.status_code, original.content)
        served_json = [u for u in stored if c2.get("/api/artifact", params={"uri": u}).status_code == 200]
        assert len(served_json) >= 3  # geometry, design graph, similar parts
        assert c2.get(f"/api/runs/{run_id}/lineage").json() == c.get(f"/api/runs/{run_id}/lineage").json()
    assert c2.get(f"/api/runs/{run_ids[0]}/report.docx").content == doc


def test_restore_refuses_unsafe_or_damaged_archives(tmp_path):
    data = tmp_path / "data"
    (data / "fabric").mkdir(parents=True)
    (data / "fabric" / "a.json").write_text("{}", encoding="utf-8")
    bk.backup(data, tmp_path / "ok.zip")

    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(bk.BackupError, match="not empty"):
        bk.restore(tmp_path / "ok.zip", occupied)
    assert (occupied / "keep.txt").read_text(encoding="utf-8") == "x"

    # Zip slip: a member that would land outside the target folder.
    manifest = json.loads(zipfile.ZipFile(tmp_path / "ok.zip").read(bk.MANIFEST))
    evil = dict(manifest["files"][0], path="../escaped.txt")
    with zipfile.ZipFile(tmp_path / "slip.zip", "w") as zf:
        zf.writestr("../escaped.txt", "{}")
        zf.writestr(bk.MANIFEST, json.dumps(manifest | {"files": [evil]}))
    with pytest.raises(bk.BackupError, match="not allowed"):
        bk.restore(tmp_path / "slip.zip", tmp_path / "t1")
    assert not (tmp_path / "escaped.txt").exists() and not (tmp_path / "t1").exists()

    # A changed file fails its hash, and nothing is left behind.
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as zf:
        zf.writestr("fabric/a.json", "{changed}")
        zf.writestr(bk.MANIFEST, json.dumps(manifest))
    with pytest.raises(bk.BackupError, match="does not match"):
        bk.verify(tmp_path / "bad.zip")
    with pytest.raises(bk.BackupError, match="does not match"):
        bk.restore(tmp_path / "bad.zip", tmp_path / "t2")
    assert not (tmp_path / "t2").exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".t2.restoring-")]

    # A file the manifest does not list is refused.
    with zipfile.ZipFile(tmp_path / "extra.zip", "w") as zf:
        zf.writestr("fabric/a.json", "{}")
        zf.writestr("fabric/b.json", "{}")
        zf.writestr(bk.MANIFEST, json.dumps(manifest))
    with pytest.raises(bk.BackupError, match="does not list"):
        bk.restore(tmp_path / "extra.zip", tmp_path / "t3")
    assert (
        bk.main(
            ["restore", "--archive", str(tmp_path / "extra.zip"), "--data-dir", str(Path(tmp_path, "t4"))]
        )
        == 1
    )


def _one_file_archive(path: Path, member: bytes, listed: dict) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("fabric/a.json", member)
        zf.writestr(bk.MANIFEST, json.dumps({"created": "x", "source": "data", "files": [listed]}))


def test_restore_refuses_a_member_larger_than_its_manifest_entry_without_writing_it(tmp_path):
    """Review 2026-11-27: restore decompressed a whole member before comparing its size (zip bomb)."""
    big = b"\0" * (8 << 20)  # 8 MiB of zeros; the manifest says 2 bytes
    listed = {"path": "fabric/a.json", "bytes": 2, "sha256": "0" * 64, "method": "copy"}
    _one_file_archive(tmp_path / "bomb.zip", big, listed)
    assert (tmp_path / "bomb.zip").stat().st_size < 100_000
    with pytest.raises(bk.BackupError, match="size in the archive does not match"):
        bk.restore(tmp_path / "bomb.zip", tmp_path / "t")
    with pytest.raises(bk.BackupError, match="size in the archive does not match"):
        bk.verify(tmp_path / "bomb.zip")
    assert not (tmp_path / "t").exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".t.restoring-")]

    # Past the header check, the copy itself stops one byte after the manifest's size.
    entry = bk.FileEntry(path="fabric/a.json", bytes=2, sha256="0" * 64, method="copy")
    out = tmp_path / "copied.bin"
    with zipfile.ZipFile(tmp_path / "bomb.zip") as zf, pytest.raises(bk.BackupError, match="larger than"):
        bk._copy_member(zf, entry, out)
    assert out.stat().st_size <= 2


def test_restore_refuses_an_archive_larger_than_the_free_space(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "fabric").mkdir(parents=True)
    (data / "fabric" / "a.json").write_text("{}", encoding="utf-8")
    bk.backup(data, tmp_path / "ok.zip")
    monkeypatch.setattr(bk.shutil, "disk_usage", lambda _p: SimpleNamespace(total=10, used=9, free=1))
    with pytest.raises(bk.BackupError, match="free next to"):
        bk.restore(tmp_path / "ok.zip", tmp_path / "t")
    assert not (tmp_path / "t").exists()


def test_restore_refuses_duplicate_paths(tmp_path):
    listed = {"path": "fabric/a.json", "bytes": 2, "sha256": "0" * 64, "method": "copy"}
    with zipfile.ZipFile(tmp_path / "dup.zip", "w") as zf:
        zf.writestr(bk.MANIFEST, json.dumps({"created": "x", "source": "d", "files": [listed, listed]}))
        zf.writestr("fabric/a.json", "{}")
    with pytest.raises(bk.BackupError, match="same path twice"):
        bk.restore(tmp_path / "dup.zip", tmp_path / "t")
