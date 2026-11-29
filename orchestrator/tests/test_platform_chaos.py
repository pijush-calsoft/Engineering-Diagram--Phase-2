"""Chaos test (plan Phase 6 "Hardening": "kill blocks mid-run"; AC-P6-08).

Two interruptions, both on stub blocks so the test is about the orchestrator and console, not a solver:

1. A block raises once mid-run. The run shows as stopped with the completed blocks kept, and
   ``POST /api/runs/{id}/resume`` takes it to completion; the failed block runs again, the earlier ones
   do not.
2. The console process is killed (hard kill, no clean-up) while a block is running. A new Console on the
   same data folder lists the run from ``console_runs.jsonl`` as stopped, with the blocks completed before
   the kill, and resumes it to completion through the API.
"""

import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import edp_orchestrator.server as server
from edp_eval.synth import write_set
from edp_orchestrator.server import Console, create_app

STAGES = 8


@pytest.fixture()
def stubs(monkeypatch):
    """Every block a stub (no registered blocks), in this process."""
    monkeypatch.setattr(server, "discover_blocks", lambda: {})


@pytest.fixture()
def golden(tmp_path) -> Path:
    write_set(tmp_path / "golden", 1, seed=6, uri_prefix="s3://edp-fabric/golden")
    return tmp_path / "golden"


def wait(client: TestClient, run_id: str) -> dict:
    for _ in range(400):
        view = client.get(f"/api/runs/{run_id}").json()
        if not view["running"]:
            return view
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_a_block_that_fails_once_stops_the_run_and_resume_completes_it(stubs, golden, tmp_path):
    console = Console(tmp_path / "data", golden)
    c = TestClient(create_app(console))
    calls: list[str] = []
    for b in console.blocks:
        run = b.run

        def counted(req: Any, run: Any = run, name: str = b.name) -> Any:
            calls.append(name)
            if name == "b6_solvers" and calls.count(name) == 1:
                raise RuntimeError("block killed mid-run")
            return run(req)

        b.run = counted  # type: ignore[method-assign]

    name = c.get("/api/samples").json()[0]
    run_id = c.post("/api/runs/sample", params={"name": name}).json()["run_id"]
    view = wait(c, run_id)
    assert view["status"]["state"] == "stopped" and view["status"]["next"] == ["b6_solvers"]
    assert [r["block"] for r in view["status"]["results"]] == [b.name for b in console.blocks[:5]]
    assert len(view["artifacts"]) == 5
    events = c.get(f"/api/runs/{run_id}/events").text
    assert "event: run.block.failed" in events
    assert (
        c.post(f"/api/runs/{run_id}/review", json={"decision": "approve", "reviewer": "x"}).status_code == 409
    )

    assert c.post(f"/api/runs/{run_id}/resume").status_code == 200
    view = wait(c, run_id)
    assert view["status"]["state"] == "completed" and len(view["status"]["results"]) == STAGES
    assert len(view["artifacts"]) == STAGES  # nothing registered twice
    assert [calls.count(b.name) for b in console.blocks] == [1, 1, 1, 1, 1, 2, 1, 1]
    assert c.post(f"/api/runs/{run_id}/resume").status_code == 409  # completed runs are not resumed
    assert c.post("/api/runs/run-nope/resume").status_code == 404
    assert len(c.get(f"/api/runs/{run_id}/lineage").json()) >= STAGES


CHILD = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    import edp_orchestrator.server as server

    server.discover_blocks = lambda: {}
    data, golden, marker = (Path(a) for a in sys.argv[1:4])
    console = server.Console(data, golden)

    def hang(req):
        marker.write_text(req.run_id, encoding="utf-8")
        time.sleep(600)

    console.blocks[3].run = hang  # b4_generation never returns: the process is killed in it
    name = sorted(p.name for p in golden.glob("*.dxf"))[0]
    console.start(name, (golden / name).read_bytes(), data_class="synthetic")
    time.sleep(600)
    """
)


def test_a_killed_console_process_leaves_a_stopped_run_that_a_new_console_resumes(stubs, golden, tmp_path):
    data, marker = tmp_path / "data", tmp_path / "in-block.txt"
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    child = subprocess.Popen(
        [sys.executable, str(script), str(data), str(golden), str(marker)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        for _ in range(1200):
            if marker.exists() or child.poll() is not None:
                break
            time.sleep(0.05)
        assert marker.exists(), child.stderr.read().decode(errors="replace") if child.stderr else ""
        run_id = marker.read_text(encoding="utf-8")
    finally:
        child.kill()  # hard kill: no finally blocks, no clean shutdown
        child.wait(timeout=30)
        if child.stderr:
            child.stderr.close()

    restarted = Console(data, golden)
    c = TestClient(create_app(restarted))
    runs = {r["run_id"]: r for r in c.get("/api/runs").json()}
    assert runs[run_id]["state"] == "stopped" and not runs[run_id]["running"]
    view = c.get(f"/api/runs/{run_id}").json()
    assert [r["block"] for r in view["status"]["results"]] == [
        "b1_parser",
        "b2_interpretation",
        "b3_knowledge_graph",
    ]
    assert view["status"]["next"] == ["b4_generation"] and len(view["artifacts"]) == 3
    assert c.get("/api/review-queue").json() == []  # a stopped run is not waiting for a reviewer

    assert c.post(f"/api/runs/{run_id}/resume").status_code == 200
    view = wait(c, run_id)
    assert view["status"]["state"] == "completed" and len(view["status"]["results"]) == STAGES
    assert len(view["artifacts"]) == STAGES
    assert view["upload"]["filename"].endswith(".dxf")
