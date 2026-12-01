"""Each block runs once per run around review stops, unless a person asks for a rerun.

Block 8 always stops for engineer sign-off and may call a model (narrative, judge), so running it
twice in one run repeats model calls and cost. These tests count block calls with stub blocks
through every path that passes a review stop: the LangGraph interrupt before ``review``, the
``update_state`` a decision makes, a process restart, ``resume``, a stale second decision, and the
console's review, resume and rerun calls.

Finding behind them: a block-8 run writes ``report.json``, then ``report.docx``, then ``report.pdf``,
and every Fabric write is a new commit folder holding a copy of all the run's earlier files
(``FabricStore.write``). One block-8 run therefore leaves three ``b8_report.report.json`` files,
two ``.docx`` and one ``.pdf`` in the run's dataset folder; the checkpoint shows the block ran once.
"""

import io
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from edp_catalogue import Catalogue
from edp_contracts import BlockRequest, BlockResult
from edp_eval.synth.dxf_writer import generate
from edp_eval.synth.profiles import PROFILES
from edp_fabric import FabricStore
from edp_kit import InMemoryEventBus
from edp_orchestrator import Orchestrator, StubBlock, stub_blocks
from edp_orchestrator.server import Console, create_app

NAMES = [b.name for b in stub_blocks()]


def _dxf() -> bytes:
    doc, _ = generate(PROFILES["asme"], "bracket", 3, seed=5)
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


class Env:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bus = InMemoryEventBus()
        self.fabric = FabricStore(root / "fabric", self.bus)
        self.catalogue = Catalogue(root / "catalogue.sqlite", self.bus)
        self.art = self.fabric.ingest("bracket.dxf", _dxf(), uploader="engineer").as_artifact()

    def orchestrator(self, blocks: list[StubBlock]) -> Orchestrator:
        return Orchestrator(blocks, self.catalogue, self.bus, self.root / "checkpoints.sqlite")


def reviewing(*stops: str) -> list[StubBlock]:
    blocks = stub_blocks()
    for b in blocks:
        if b.name in stops:
            b.status = "needs_review"
    return blocks


def runs_per_block(blocks: list[StubBlock], run_id: str) -> dict[str, int]:
    return {b.name: b.calls.count(run_id) for b in blocks}


ONCE = dict.fromkeys(NAMES, 1)


@pytest.mark.parametrize("stop", NAMES)
def test_one_review_stop_runs_every_block_once(tmp_path, stop):
    env = Env(tmp_path)
    blocks = reviewing(stop)
    orch = env.orchestrator(blocks)
    paused = orch.start("r", [env.art])
    assert paused.state == "awaiting_review" and paused.results[-1]["block"] == stop
    done = orch.review("r", "approve", reviewer="design-lead")
    assert done.state == "completed"
    assert runs_per_block(blocks, "r") == ONCE
    assert [r["block"] for r in done.results] == NAMES
    assert [(r["block"], r["decision"]) for r in done.reviews] == [(stop, "approve")]


def test_several_review_stops_including_block_8_sign_off(tmp_path):
    env = Env(tmp_path)
    blocks = reviewing("b2_interpretation", "b6_solvers", "b8_report")
    orch = env.orchestrator(blocks)
    status = orch.start("r", [env.art])
    stopped_at = []
    while status.state == "awaiting_review":
        stopped_at.append(status.results[-1]["block"])
        status = orch.review("r", "approve", reviewer="design-lead")
    assert stopped_at == ["b2_interpretation", "b6_solvers", "b8_report"]
    assert status.state == "completed" and runs_per_block(blocks, "r") == ONCE
    assert [r["block"] for r in status.reviews] == stopped_at


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_block_8_sign_off_does_not_run_block_8_again(tmp_path, decision):
    env = Env(tmp_path)
    blocks = reviewing("b8_report")
    orch = env.orchestrator(blocks)
    orch.start("r", [env.art])
    final = orch.review("r", decision, reviewer="engineer")
    assert final.state == ("completed" if decision == "approve" else "rejected")
    assert runs_per_block(blocks, "r") == ONCE
    reports = [r for r in env.catalogue.by_run("r") if r.artifact.kind == "report"]
    assert len(reports) == 1


def test_restart_while_awaiting_review_runs_nothing_again(tmp_path):
    env = Env(tmp_path)
    blocks = reviewing("b6_solvers", "b8_report")
    env.orchestrator(blocks).start("r", [env.art])
    # New orchestrator instances on the same checkpoint store stand in for process restarts.
    assert env.orchestrator(blocks).status("r").state == "awaiting_review"
    assert env.orchestrator(blocks).review("r", "approve", "lead").state == "awaiting_review"
    assert env.orchestrator(blocks).review("r", "approve", "engineer").state == "completed"
    assert runs_per_block(blocks, "r") == ONCE


def test_resume_does_not_pass_a_review_stop(tmp_path):
    # resume() is for a run that stopped mid-block; it must not run the review step or the next block.
    env = Env(tmp_path)
    blocks = reviewing("b8_report")
    orch = env.orchestrator(blocks)
    orch.start("r", [env.art])
    with pytest.raises(ValueError, match="waiting for review"):
        orch.resume("r")
    assert orch.status("r").state == "awaiting_review"
    assert orch.review("r", "approve", "engineer").state == "completed"
    assert runs_per_block(blocks, "r") == ONCE


@pytest.mark.parametrize("stop", [None, "b8_report"])
def test_resume_of_a_finished_run_runs_nothing(tmp_path, stop):
    env = Env(tmp_path)
    blocks = reviewing(stop) if stop else stub_blocks()
    orch = env.orchestrator(blocks)
    status = orch.start("r", [env.art])
    if stop:
        status = orch.review("r", "reject", "engineer")
    before = status.model_dump()
    with pytest.raises(ValueError, match="not stopped"):
        orch.resume("r")
    assert orch.status("r").model_dump() == before
    assert runs_per_block(blocks, "r") == ONCE


def test_a_stale_decision_does_not_approve_the_next_stop(tmp_path):
    # Two clicks on "approve" for block 6 queue two reviews; the second must not sign off block 8.
    env = Env(tmp_path)
    blocks = reviewing("b6_solvers", "b8_report")
    orch = env.orchestrator(blocks)
    orch.start("r", [env.art])
    assert orch.review("r", "approve", "lead", block="b6_solvers").state == "awaiting_review"
    with pytest.raises(ValueError, match="b8_report"):
        orch.review("r", "approve", "lead", block="b6_solvers")
    status = orch.status("r")
    assert status.state == "awaiting_review" and [r["block"] for r in status.reviews] == ["b6_solvers"]
    assert orch.review("r", "approve", "engineer", block="b8_report").state == "completed"
    assert runs_per_block(blocks, "r") == ONCE


class CrashOnceAfterReview(StubBlock):
    def run(self, req: BlockRequest) -> BlockResult:
        if "crashed" not in self.calls:
            self.calls.append("crashed")
            raise RuntimeError("simulated crash")
        return super().run(req)


def test_crash_after_a_review_resumes_only_the_crashed_block(tmp_path):
    env = Env(tmp_path)
    blocks = reviewing("b6_solvers", "b8_report")
    blocks[6] = CrashOnceAfterReview("b7_surrogate", blocks[6].accepts, blocks[6].produces)
    orch = env.orchestrator(blocks)
    orch.start("r", [env.art])
    stopped = orch.review("r", "approve", "lead")
    assert stopped.state == "stopped" and stopped.next == ["b7_surrogate"] and stopped.error
    assert env.orchestrator(blocks).resume("r").state == "awaiting_review"
    assert orch.review("r", "approve", "engineer").state == "completed"
    assert runs_per_block(blocks, "r") == ONCE  # the crashed attempt recorded no run id
    assert [r["block"] for r in orch.status("r").reviews] == ["b6_solvers", "b8_report"]


# --- console ----------------------------------------------------------------------------------


@pytest.fixture()
def console(tmp_path):
    con = Console(tmp_path / "data", None)
    blocks = reviewing("b6_solvers", "b8_report")
    con.blocks = list(blocks)
    con.orchestrator = Orchestrator(blocks, con.catalogue, con.bus, tmp_path / "data" / "stub_cp.sqlite")
    return TestClient(create_app(con)), con, blocks


def wait(c: TestClient, run_id: str) -> dict:
    for _ in range(400):
        view = c.get(f"/api/runs/{run_id}").json()
        if not view["running"]:
            return view
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def approve_all(c: TestClient, run_id: str) -> dict:
    view = wait(c, run_id)
    while view["status"]["state"] == "awaiting_review":
        r = c.post(f"/api/runs/{run_id}/review", json={"decision": "approve", "reviewer": "engineer"})
        assert r.status_code == 200
        view = wait(c, run_id)
    return view


def test_console_review_resume_and_rerun_run_each_block_once_per_run(console):
    c, con, blocks = console
    first = con.start("bracket.dxf", _dxf(), "synthetic", domain_pack="construction").run_id
    assert approve_all(c, first)["status"]["state"] == "completed"
    # A finished run cannot be resumed or reviewed again.
    assert c.post(f"/api/runs/{first}/resume").status_code == 409
    assert (
        c.post(f"/api/runs/{first}/review", json={"decision": "approve", "reviewer": "x"}).status_code == 409
    )
    # A person asks for a rerun: a new run, each block once in it; the first run is untouched.
    second = c.post(f"/api/runs/{first}/rerun", json={"overrides": {"thickness": 30}}).json()["run_id"]
    assert approve_all(c, second)["status"]["state"] == "completed"
    third = c.post(f"/api/runs/{second}/rerun", json={"overrides": {"thickness": 20}}).json()["run_id"]
    assert approve_all(c, third)["status"]["state"] == "completed"
    for run_id in (first, second, third):
        assert runs_per_block(blocks, run_id) == ONCE
        assert len([r for r in con.catalogue.by_run(run_id) if r.artifact.kind == "report"]) == 1
    assert sum(len(b.calls) for b in blocks) == 3 * len(NAMES)


# The refused second approval must not surface as an unhandled exception in the console's worker thread.
@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_console_double_approve_does_not_sign_off_block_8(console):
    c, con, blocks = console
    run_id = con.start("bracket.dxf", _dxf(), "synthetic", domain_pack="construction").run_id
    view = wait(c, run_id)
    assert view["status"]["results"][-1]["block"] == "b6_solvers"
    # Two approvals of block 6 sent before the first one is processed.
    with con.lock:
        for _ in range(2):
            body = {"decision": "approve", "reviewer": "lead"}
            assert c.post(f"/api/runs/{run_id}/review", json=body).status_code == 200
    view = wait(c, run_id)
    for _ in range(100):  # the second review thread may still be waiting for the lock
        if not con.running:
            break
        time.sleep(0.02)
    view = wait(c, run_id)
    assert view["status"]["state"] == "awaiting_review"
    assert view["status"]["results"][-1]["block"] == "b8_report"
    assert [r["block"] for r in view["status"]["reviews"]] == ["b6_solvers"]
    assert runs_per_block(blocks, run_id) == ONCE


def test_console_review_naming_an_earlier_stop_is_refused(console):
    # The console sends the block it showed; a decision for a stop the run has left gets 409.
    c, con, blocks = console
    run_id = con.start("bracket.dxf", _dxf(), "synthetic", domain_pack="construction").run_id
    assert wait(c, run_id)["status"]["results"][-1]["block"] == "b6_solvers"
    body = {"decision": "approve", "reviewer": "lead", "block": "b6_solvers"}
    assert c.post(f"/api/runs/{run_id}/review", json=body).status_code == 200
    view = wait(c, run_id)
    assert view["status"]["results"][-1]["block"] == "b8_report"
    stale = c.post(f"/api/runs/{run_id}/review", json=body)
    assert stale.status_code == 409 and "b8_report" in stale.json()["detail"]
    signed = {"decision": "approve", "reviewer": "engineer", "block": "b8_report"}
    assert c.post(f"/api/runs/{run_id}/review", json=signed).status_code == 200
    view = wait(c, run_id)
    assert view["status"]["state"] == "completed"
    assert [r["block"] for r in view["status"]["reviews"]] == ["b6_solvers", "b8_report"]
    assert runs_per_block(blocks, run_id) == ONCE


def test_fabric_copies_explain_three_report_files_from_one_block_8_run(tmp_path):
    # The observation that started this: three report.json, two .docx, one .pdf for one run.
    fabric = FabricStore(tmp_path / "fabric")
    for name in ("report.json", "report.docx", "report.pdf"):
        fabric.write("r", "b8_report", name, name.encode())
    folder = tmp_path / "fabric" / "cleaned" / "run-r"
    count = {
        n: len(list(folder.glob(f"*/b8_report.{n}"))) for n in ("report.json", "report.docx", "report.pdf")
    }
    assert count == {"report.json": 3, "report.docx": 2, "report.pdf": 1}
