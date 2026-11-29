"""Load test (plan Phase 6 "Hardening": "load test (concurrent runs)"; AC-P6-08).

The console API is served by a real uvicorn server on a loopback port, and N clients send their run
requests at the same moment: half start a sample run, half upload the same drawing (so concurrent ingests
of one file land on the same Fabric commit). Every block is a stub that waits ``BLOCK_SECONDS``.

What is checked: every request is answered, every run completes with all 8 blocks, every run has its own
id, its line in ``console_runs.jsonl``, its 8 catalogue entries and its 8 completed-block events; nothing
is lost or duplicated.

Concurrency is honest: the console runs one pipeline at a time (``Console.lock``), so runs queue, and the
time to finish all of them grows with N. The plan gives no concurrency level (TBD-AC-11); ``N`` and
``BLOCK_SECONDS`` are starting values for this test (OD-67), not plan values. Timings are printed
(``pytest -s``) for the record.
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
import uvicorn

import edp_orchestrator.server as server
from edp_contracts.events import RUN_BLOCK_COMPLETED
from edp_eval.synth import write_set
from edp_orchestrator.server import Console, create_app

N = 20  # concurrent run requests: a starting value (OD-67; TBD-AC-11), not a plan value
BLOCK_SECONDS = 0.02  # stub block duration: a starting value (OD-67), not a plan value
STAGES = 8


@pytest.fixture()
def live(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "discover_blocks", lambda: {})
    golden = tmp_path / "golden"
    write_set(golden, 2, seed=6, uri_prefix="s3://edp-fabric/golden")
    console = Console(tmp_path / "data", golden)
    for b in console.blocks:
        run = b.run

        def slow(req: Any, run: Any = run) -> Any:
            time.sleep(BLOCK_SECONDS)
            return run(req)

        b.run = slow  # type: ignore[method-assign]
    srv = uvicorn.Server(uvicorn.Config(create_app(console), host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    port = srv.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", console, golden
    srv.should_exit = True
    thread.join(timeout=10)


def test_concurrent_run_requests_all_complete_and_nothing_is_lost(live):
    base, console, golden = live
    samples = httpx.get(f"{base}/api/samples").json()
    drawing = next(golden.glob("*.dxf"))
    gate = threading.Barrier(N)

    def request(i: int) -> tuple[float, str]:
        with httpx.Client(base_url=base, timeout=60) as c:
            gate.wait()  # all N requests leave together
            t0 = time.perf_counter()
            if i % 2:
                r = c.post("/api/runs", files={"file": (drawing.name, drawing.read_bytes())})
            else:
                r = c.post("/api/runs/sample", params={"name": samples[i % len(samples)]})
            r.raise_for_status()
            return time.perf_counter() - t0, r.json()["run_id"]

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=N) as pool:
        answers = list(pool.map(request, range(N)))
    accepted_s = time.perf_counter() - t0
    run_ids = [r for _, r in answers]
    assert len(set(run_ids)) == N

    with httpx.Client(base_url=base, timeout=60) as c:
        for _ in range(1200):
            listed = c.get("/api/runs").json()
            if not any(r["running"] for r in listed):
                break
            time.sleep(0.05)
        done_s = time.perf_counter() - t0
        listed = {r["run_id"]: r for r in c.get("/api/runs").json()}
        assert set(listed) == set(run_ids)
        assert all(r["state"] == "completed" for r in listed.values())
        for run_id in run_ids:
            view = c.get(f"/api/runs/{run_id}").json()
            assert len(view["status"]["results"]) == STAGES and len(view["artifacts"]) == STAGES

    lines = [json.loads(x) for x in console.records.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert sorted(x["run_id"] for x in lines) == sorted(run_ids)
    completed = [e.payload["run_id"] for e in console.bus.history if e.subject == RUN_BLOCK_COMPLETED]
    assert all(completed.count(r) == STAGES for r in run_ids)
    serial_floor = N * STAGES * BLOCK_SECONDS
    print(
        f"\nload: {N} concurrent requests; slowest answer {max(s for s, _ in answers):.2f} s; all accepted "
        f"after {accepted_s:.2f} s; all {N} runs completed after {done_s:.2f} s "
        f"(block time alone, run one at a time under Console.lock: {serial_floor:.2f} s)"
    )
    assert done_s >= serial_floor  # runs are serialised; they do not overlap
