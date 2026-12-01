import pytest
from fastapi.testclient import TestClient

from edp_catalogue import Catalogue, create_app
from edp_contracts import Artifact, SourceLocator
from edp_contracts.events import CATALOGUE_LINEAGE_RECORDED
from edp_kit import InMemoryEventBus


def art(*handles: str, file_id: str = "f1") -> Artifact:
    locs = [SourceLocator(file_id=file_id, version="c1", handle=h, confidence=0.9) for h in handles]
    return Artifact(
        kind="geometry", uri="fabric://cleaned/ds/c1/geometry.json", schema_version="0.1.0", sources=locs
    )


def test_register_keeps_every_locator_in_order(tmp_path):
    bus = InMemoryEventBus()
    cat = Catalogue(tmp_path / "cat.sqlite", bus)
    aid = cat.register("r1", "b1_parser", "0.1", art("8A", "8F", "AE"))
    assert [s.handle for s in cat.lineage(aid)] == ["8A", "8F", "AE"]
    rec = cat.get(aid)
    assert rec.block == "b1_parser" and rec.artifact.kind == "geometry"
    assert bus.subjects() == [CATALOGUE_LINEAGE_RECORDED]
    assert bus.history[0].payload["output_item"] == aid


def test_trace_back_from_a_file(tmp_path):
    cat = Catalogue(tmp_path / "cat.sqlite")
    a = cat.register("r1", "b1_parser", "0.1", art("1"))
    b = cat.register("r1", "b2_interpretation", "0.1", art("2"))
    cat.register("r2", "b1_parser", "0.1", art("3", file_id="other"))
    assert [r.id for r in cat.derived_from("f1")] == [a, b]
    assert len(cat.by_run("r1")) == 2


def test_catalogue_persists_across_connections(tmp_path):
    path = tmp_path / "cat.sqlite"
    aid = Catalogue(path).register("r1", "b1_parser", "0.1", art("1"))
    assert Catalogue(path).lineage(aid)[0].handle == "1"


def test_api(tmp_path):
    cat = Catalogue(tmp_path / "cat.sqlite")
    aid = cat.register("r1", "b1_parser", "0.1", art("1"))
    client = TestClient(create_app(cat))
    assert client.get(f"/artifacts/{aid}/lineage").json()[0]["handle"] == "1"
    assert client.get("/artifacts/nope/lineage").status_code == 404
    assert len(client.get("/runs/r1/artifacts").json()) == 1
    with pytest.raises(KeyError):
        cat.get("nope")


def test_catalogue_one_connection_serves_writer_and_reader_threads(tmp_path):
    # One Catalogue shared by a writer thread and reader threads (as the console shares it between its
    # pipeline and request threads). Without the catalogue's lock the shared SQLite connection raised
    # sqlite3.InterfaceError and returned rows of another query (console e2e tests, 2026-11-27).
    import threading

    cat = Catalogue(tmp_path / "cat.sqlite")
    errors: list[BaseException] = []
    done = threading.Event()

    def write() -> None:
        try:
            for i in range(60):
                cat.register("r1", "b1_parser", "0.1", art(f"H{i}", f"K{i}", file_id=f"f{i}"))
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)
        finally:
            done.set()

    def read() -> None:
        try:
            for _ in range(2000):  # bounded: a starved writer must not hang the test
                for rec in cat.by_run("r1"):
                    hs = [s.handle for s in rec.artifact.sources]
                    assert len(hs) == 2 and hs[0][1:] == hs[1][1:], hs  # this record's own locators
                    assert [r.id for r in cat.derived_from(rec.artifact.sources[0].file_id)] == [rec.id]
                if done.is_set():
                    return
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=write)] + [threading.Thread(target=read) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    assert not errors, errors[:3]
    assert len(cat.by_run("r1")) == 60
