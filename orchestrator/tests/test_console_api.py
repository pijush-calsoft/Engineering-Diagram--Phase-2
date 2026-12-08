import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from edp_eval.synth import write_set
from edp_gateway import Gateway, GatewayConfig
from edp_gateway.backend import Reply
from edp_orchestrator.server import Console, create_app


@pytest.fixture()
def client(tmp_path):
    golden = tmp_path / "golden"
    write_set(golden, 2, seed=6, uri_prefix="s3://edp-fabric/golden")
    console = Console(tmp_path / "data", golden)
    return TestClient(create_app(console)), console


def ask_review(block: Any) -> None:
    """Make a block stop the run for review, whether it is a stub or a real block."""
    run = block.run

    def wrapped(req: Any) -> Any:
        return run(req).model_copy(update={"status": "needs_review"})

    block.run = wrapped


def wait(client: TestClient, run_id: str) -> dict:
    for _ in range(200):
        view = client.get(f"/api/runs/{run_id}").json()
        if not view["running"]:
            return view
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_blocks_list_real_and_stub(client):
    c, _ = client
    listed = c.get("/api/blocks").json()
    blocks = {b["name"]: b["real"] for b in listed if b["pipeline"] == "drawing"}
    assert len(blocks) == 8 and all(blocks.values())  # no stub left since block 7 was built


def test_sample_run_end_to_end(client):
    c, _ = client
    name = c.get("/api/samples").json()[0]
    started = c.post("/api/runs/sample", params={"name": name}).json()
    view = wait(c, started["run_id"])
    assert view["status"]["state"] == "completed" and len(view["status"]["results"]) == 8
    kinds = {a["kind"]: a["uri"] for a in view["artifacts"]}
    geometry = c.get("/api/artifact", params={"uri": kinds["geometry"]}).json()
    graph = c.get("/api/artifact", params={"uri": kinds["design_graph"]}).json()
    assert geometry["entities"] and any(n["kind"] == "feature" for n in graph["nodes"])
    events = c.get(f"/api/runs/{started['run_id']}/events").text
    assert "event: run.planned" in events and events.count("event: run.block.completed") == 8
    assert events.rstrip().endswith("data: {}")


def test_upload_review_and_errors(client, tmp_path):
    c, console = client
    bad = c.post("/api/runs", files={"file": ("x.dxf", b"not a drawing")})
    assert bad.status_code == 415
    path = next((tmp_path / "golden").glob("*.dxf"))
    # b7 asks for review. Blocks 4 to 8 pass a run with no domain pack through.
    ask_review(console.blocks[6])
    started = c.post("/api/runs", files={"file": (path.name, path.read_bytes())}).json()
    assert wait(c, started["run_id"])["status"]["state"] == "awaiting_review"
    assert (
        c.post(
            f"/api/runs/{started['run_id']}/review", json={"decision": "approve", "reviewer": "lead"}
        ).status_code
        == 200
    )
    assert wait(c, started["run_id"])["status"]["state"] == "completed"
    assert (
        c.post(
            f"/api/runs/{started['run_id']}/review", json={"decision": "approve", "reviewer": "lead"}
        ).status_code
        == 409
    )
    assert c.get("/api/runs/run-nope").status_code == 404
    assert c.get("/api/artifact", params={"uri": "fabric://raw/x/y/z"}).status_code == 400
    assert c.post("/api/runs/sample", params={"name": "../secret.dxf"}).status_code == 404


def test_runs_survive_a_restart_and_can_still_be_reviewed(client, tmp_path):
    # A demo or a review must not lose its runs when the server restarts.
    c, console = client
    ask_review(console.blocks[6])
    name = c.get("/api/samples").json()[0]
    first = c.post("/api/runs/sample", params={"name": name}).json()["run_id"]
    assert wait(c, first)["status"]["state"] == "awaiting_review"

    restarted = Console(tmp_path / "data", tmp_path / "golden")
    ask_review(restarted.blocks[6])
    c2 = TestClient(create_app(restarted))
    runs = {r["run_id"]: r for r in c2.get("/api/runs").json()}
    assert runs[first]["filename"] == name and runs[first]["data_class"] == "synthetic"
    assert runs[first]["state"] == "awaiting_review" and not runs[first]["running"]
    view = c2.get(f"/api/runs/{first}").json()
    assert view["upload"]["filename"] == name and view["artifacts"]
    c2.post(f"/api/runs/{first}/review", json={"decision": "approve", "reviewer": "lead"})
    assert wait(c2, first)["status"]["state"] == "completed"


class FakeModel:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def complete(self, model: str, messages: list[dict[str, Any]], **options: Any) -> Reply:
        self.messages = messages
        reply = {"answer": "It is in the title block.", "citations": ["TB.material"], "from_facts": True}
        return Reply(json.dumps(reply), model, 50, 10, 0.0005, "test")

    def embed(self, model: str, texts: list[str], **options: Any) -> Any:
        raise NotImplementedError


def gateway(tmp_path, key: str = "k") -> tuple[Gateway, FakeModel]:
    fake = FakeModel()
    cfg = GatewayConfig(
        api_key=key,
        provider="openai",
        models={"text": "m"},
        embedding_model=None,
        budget_usd=None,
        redact_terms=(),
        timeout_s=None,
        max_retries=None,
        data_dir=tmp_path / "gw",
    )
    return Gateway(cfg, backend=fake), fake


def test_chat_answers_with_citations_from_the_run(tmp_path):
    gw, fake = gateway(tmp_path)
    golden = tmp_path / "golden"
    write_set(golden, 1, seed=6, uri_prefix="s3://edp-fabric/golden")
    c = TestClient(create_app(Console(tmp_path / "data", golden, gateway=gw)))
    assert c.get("/api/chat").json() == {"available": True, "reason": None, "model": "m"}
    run_id = c.post("/api/runs/sample", params={"name": c.get("/api/samples").json()[0]}).json()["run_id"]
    wait(c, run_id)
    ans = c.post(f"/api/runs/{run_id}/chat", json={"question": "What material?", "history": []}).json()
    assert ans["from_facts"] and ans["citations"][0]["id"] == "TB.material"
    assert ans["citations"][0]["handles"]  # the citation points back into the drawing
    assert "[TB.material]" in fake.messages[1]["content"][0]["text"]
    row = gw.usage.calls()[0]
    assert row["data_class"] == "synthetic" and row["run_id"] == run_id
    assert c.get("/api/usage").json() == {"spent_usd": 0.0005, "calls": 1}
    assert c.post(f"/api/runs/{run_id}/chat", json={"question": " "}).status_code == 400
    assert c.post("/api/runs/run-nope/chat", json={"question": "q"}).status_code == 404


def test_chat_is_unavailable_without_a_key(tmp_path):
    gw, _ = gateway(tmp_path, key="")
    c = TestClient(create_app(Console(tmp_path / "data", None, gateway=gw)))
    status = c.get("/api/chat").json()
    assert not status["available"] and "OPENAI_API_KEY" in status["reason"]


def test_runs_list_source_image_and_mesh(tmp_path):
    import cv2
    import numpy as np

    from edp_eval.synth.models import write_model_set

    models = tmp_path / "models"
    write_model_set(models, 1, 3, "s3://edp-fabric/golden/models")
    gw, _ = gateway(tmp_path)
    console = Console(tmp_path / "data", [models], gateway=gw)
    c = TestClient(create_app(console))
    step = next(n for n in c.get("/api/samples").json() if n.endswith(".step"))
    run_id = c.post("/api/runs/sample", params={"name": step}).json()["run_id"]
    wait(c, run_id)
    (summary,) = c.get("/api/runs").json()
    assert summary["run_id"] == run_id and summary["kind"] == "step" and summary["data_class"] == "synthetic"
    mesh = c.get(f"/api/runs/{run_id}/mesh").json()
    assert len(mesh["indices"]) % 3 == 0 and mesh["faces"] and mesh["faces"][0]["handle"].startswith("#")
    assert c.get(f"/api/runs/{run_id}/source").status_code == 415
    png = cv2.imencode(".png", np.full((20, 30), 255, np.uint8))[1].tobytes()
    upload = console.start("scan.png", png)  # client data: the parser refuses to send it
    wait(c, upload.run_id)
    img = c.get(f"/api/runs/{upload.run_id}/source")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and img.content == png
    assert c.get(f"/api/runs/{upload.run_id}/mesh").status_code == 415
    assert c.get("/api/runs/run-nope/mesh").status_code == 404


def test_catalogue_serves_request_threads_while_the_pipeline_registers(tmp_path):
    # The console's views read the catalogue from request threads while the pipeline thread
    # registers outputs on the same SQLite connection. Unguarded, this raised
    # sqlite3.InterfaceError and returned rows of another query (console e2e tests, 2026-11-27).
    # The lock now lives in edp_catalogue.Catalogue itself.
    import threading

    from edp_catalogue import Catalogue
    from edp_contracts import Artifact, SourceLocator

    console = Console(tmp_path / "data", None)
    assert type(console.catalogue) is Catalogue
    cat = console.catalogue
    errors: list[BaseException] = []
    done = threading.Event()

    def write() -> None:
        try:
            for i in range(40):
                loc = SourceLocator(file_id=f"f{i}", version="v", handle=f"H{i}", confidence=1.0)
                art = Artifact(
                    kind="geometry", uri=f"fabric://cleaned/r/{i}.json", schema_version="0.1.0", sources=[loc]
                )
                cat.register("run-x", "b1_parser", "0.1.0", art)
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)
        finally:
            done.set()

    def read() -> None:
        try:
            for _ in range(400):  # bounded: a starved writer must not hang the test
                for rec in cat.by_run("run-x"):
                    assert rec.artifact.kind == "geometry" and rec.artifact.sources[0].handle
                if done.is_set():
                    return
                time.sleep(0.001)
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=write)] + [threading.Thread(target=read) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors[:3]
    assert len(cat.by_run("run-x")) == 40


def test_a_torn_line_in_the_run_list_is_skipped_and_logged(tmp_path, monkeypatch, caplog):
    """Review 2026-11-27: one line cut short in console_runs.jsonl stopped the server from starting."""
    from edp_orchestrator import server

    monkeypatch.setattr(server, "discover_blocks", lambda: {})  # stub blocks: the run list is under test
    golden = tmp_path / "golden"
    write_set(golden, 1, seed=6, uri_prefix="s3://edp-fabric/golden")
    c = TestClient(create_app(Console(tmp_path / "data", golden)))
    name = c.get("/api/samples").json()[0]
    first = c.post("/api/runs/sample", params={"name": name}).json()["run_id"]
    wait(c, first)
    records = tmp_path / "data" / "console_runs.jsonl"
    with records.open("ab") as f:
        f.write(b'{"run_id": "run-torn", "upl')  # the server was killed mid-append

    with caplog.at_level("WARNING", logger="edp_orchestrator.server"):
        restarted = Console(tmp_path / "data", golden)
    assert restarted.skipped_records == [2]
    assert "console_runs.jsonl line 2 skipped" in caplog.text
    c2 = TestClient(create_app(restarted))
    assert [r["run_id"] for r in c2.get("/api/runs").json()] == [first]

    # The next record starts on its own line, so it is not lost with the torn one.
    second = c2.post("/api/runs/sample", params={"name": name}).json()["run_id"]
    wait(c2, second)
    again = Console(tmp_path / "data", golden)
    assert again.skipped_records == [2]
    assert set(again.uploads) == {first, second}


def test_the_console_page_is_revalidated_and_its_assets_can_be_cached(tmp_path, monkeypatch):
    # A rebuilt console must be seen on the next load: the page names the new hashed bundle.
    import edp_orchestrator.server as server

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<script src="/assets/index-1.js"></script>', encoding="utf-8")
    (dist / "assets" / "index-1.js").write_text("// built", encoding="utf-8")
    monkeypatch.setattr(server, "CONSOLE_DIST", dist)
    c = TestClient(create_app(Console(tmp_path / "data", tmp_path / "golden")))
    assert c.get("/").headers["cache-control"] == "no-cache"
    assert "cache-control" not in c.get("/assets/index-1.js").headers
