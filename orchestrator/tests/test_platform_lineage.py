"""Audit trail: lineage export, review history, review queue and resume (plan Phase 6 Audit task 1; AC-P6-05).

No CalculiX: stub blocks, or the real blocks 1 to 3 on synthetic drawings with blocks 4 to 8 passed
through (no domain pack).
"""

import io
import json
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from edp_catalogue import Catalogue
from edp_catalogue.lineage import OPENLINEAGE_SCHEMA, lineage_records, openlineage_events, run_uuid
from edp_contracts import Artifact, BlockRequest, BlockResult, SourceLocator
from edp_eval.synth import write_set
from edp_eval.synth.dxf_writer import generate
from edp_eval.synth.profiles import PROFILES
from edp_fabric import FabricStore
from edp_kit import InMemoryEventBus
from edp_orchestrator import Orchestrator, StubBlock, stub_blocks
from edp_orchestrator.audit import history_times_and_reviews, run_lineage
from edp_orchestrator.server import Console, create_app

NARRATIVE = {
    "purpose": "narrative",
    "model": "m-test",
    "prompt_version": "report-v1",
    "data_class": "synthetic",
}


class ModelBlock(StubBlock):
    """A stub that reports a model call the way every block must (metrics["model_calls"])."""

    def run(self, req: BlockRequest) -> BlockResult:
        result = super().run(req)
        return result.model_copy(update={"metrics": {**result.metrics, "model_calls": [NARRATIVE]}})


class Env:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bus = InMemoryEventBus()
        self.fabric = FabricStore(root / "fabric", self.bus)
        self.catalogue = Catalogue(root / "catalogue.sqlite", self.bus)

    def orchestrator(self, blocks: list, cls: type[Orchestrator] = Orchestrator) -> Orchestrator:
        return cls(blocks, self.catalogue, self.bus, self.root / "checkpoints.sqlite")

    def upload(self) -> Artifact:
        doc, _ = generate(PROFILES["asme"], "bracket", 3, seed=5)
        buf = io.StringIO()
        doc.write(buf)
        return self.fabric.ingest("bracket.dxf", buf.getvalue().encode(), uploader="engineer").as_artifact()


def pipeline(review_at: int | None = None) -> list:
    blocks: list = stub_blocks()
    blocks[7] = ModelBlock("b8_report", {"margins", "envelope"}, {"report"})
    if review_at is not None:
        blocks[review_at].status = "needs_review"
    return blocks


def test_stub_run_export_carries_block_version_model_and_reviewer(tmp_path):
    env = Env(tmp_path)
    upload = env.upload()
    orch = env.orchestrator(pipeline(review_at=3))
    assert orch.start("run-1", [upload]).state == "awaiting_review"
    done = orch.review("run-1", "approve", reviewer="design-lead")
    assert done.state == "completed"
    assert [(r["block"], r["decision"], r["reviewer"]) for r in done.reviews] == [
        ("b4_generation", "approve", "design-lead")
    ]

    run = run_lineage(orch, "run-1")
    assert run.state == "completed" and [a.uri for a in run.inputs] == [upload.uri]
    assert all(b.started and b.completed and b.version == "0.0.0-stub" for b in run.blocks)
    assert run.blocks[1].inputs == ["stub://run-1/b1_parser/geometry"]
    records = lineage_records(env.catalogue, run, env.fabric.read)
    assert len(records) == 8 and all(r["item_kind"] == "artifact" for r in records)  # stubs: no payload
    for r in records:
        assert r["run_id"] == "run-1" and r["block_version"] == "0.0.0-stub"
        assert [(s["file_id"], s["version"]) for s in r["sources"]] == [
            (upload.sources[0].file_id, upload.sources[0].version)
        ]
    by_block = {r["block"]: r for r in records}
    assert by_block["b4_generation"]["review"]["reviewer"] == "design-lead"
    assert by_block["b4_generation"]["review"]["decision"] == "approve"
    assert by_block["b8_report"]["model_calls"] == [NARRATIVE]
    assert by_block["b1_parser"]["model_calls"] == [] and by_block["b1_parser"]["review"] is None

    events = openlineage_events(env.catalogue, run)
    assert len(events) == 1 + 2 * 8 + 1
    assert events[0]["eventType"] == "START" and events[-1]["eventType"] == "COMPLETE"
    assert {e["job"]["name"] for e in events} == {"pipeline", *(b.block for b in run.blocks)}
    b2_done = next(
        e for e in events if e["job"]["name"] == "b2_interpretation" and e["eventType"] == "COMPLETE"
    )
    assert b2_done["inputs"] == [{"namespace": "stub://run-1", "name": "b1_parser/geometry", "facets": {}}]
    assert b2_done["outputs"][0]["name"] == "b2_interpretation/design_graph"
    assert b2_done["run"]["facets"]["parent"]["run"]["runId"] == run_uuid("run-1")
    assert all(e["schemaURL"] == OPENLINEAGE_SCHEMA and uuid.UUID(e["run"]["runId"]) for e in events)


def test_pending_and_rejected_reviews(tmp_path):
    env = Env(tmp_path)
    orch = env.orchestrator(pipeline(review_at=1))
    orch.start("run-2", [env.upload()])
    pending = run_lineage(orch, "run-2")
    assert pending.state == "awaiting_review" and pending.blocks[-1].review.decision == "pending"
    assert openlineage_events(env.catalogue, pending)[-1]["job"]["name"] == "b2_interpretation"  # still open
    orch.review("run-2", "reject", reviewer="checker")
    rejected = run_lineage(orch, "run-2")
    assert rejected.state == "rejected" and rejected.blocks[-1].review.reviewer == "checker"
    assert openlineage_events(env.catalogue, rejected)[-1]["eventType"] == "ABORT"


class OldOrchestrator(Orchestrator):
    """The graph as it was before the audit fields: results without version, inputs or times, and
    review decisions kept only until the next block (no ``reviews`` list)."""

    def _block_node(self, block, nxt):  # noqa: ANN001, ANN202
        node = super()._block_node(block, nxt)
        keep = ("block", "status", "metrics", "flags")

        def old(state: Any) -> dict[str, Any]:
            out = node(state)
            out["results"] = [{k: v for k, v in r.items() if k in keep} for r in out["results"]]
            return out

        return old

    def review(self, run_id, decision, reviewer):  # noqa: ANN001, ANN201
        self.app.update_state(
            self._config(run_id), {"decision": {"decision": decision, "reviewer": reviewer}}
        )
        return self._invoke(run_id, None)


def test_runs_checkpointed_before_the_audit_fields_still_export(tmp_path):
    env = Env(tmp_path)
    upload = env.upload()
    old = env.orchestrator(pipeline(review_at=2), cls=OldOrchestrator)
    old.start("run-3", [upload])
    old.review("run-3", "approve", reviewer="design-lead")
    # Read with today's orchestrator on the same checkpoint store (a server upgrade).
    run = run_lineage(env.orchestrator(pipeline(review_at=2)), "run-3")
    assert run.state == "completed" and len(run.blocks) == 8
    b3 = run.blocks[2]
    assert b3.review and b3.review.reviewer == "design-lead" and b3.review.at
    assert all(b.started and b.completed and b.started <= b.completed for b in run.blocks)
    assert run.blocks[0].inputs == [upload.uri] and run.blocks[3].inputs == [
        "stub://run-3/b2_interpretation/design_graph"
    ]
    assert all(b.version == "0.0.0-stub" for b in run.blocks)  # from the Data Catalogue


def test_history_reading():
    snaps = [
        ("t0", "input", {}),
        ("t1", "loop", {"results": [{"block": "a"}]}),
        ("t2", "update", {"results": [{"block": "a"}], "decision": {"decision": "approve", "reviewer": "r"}}),
        ("t3", "loop", {"results": [{"block": "a"}], "decision": {"decision": "approve", "reviewer": "r"}}),
        ("t4", "loop", {"results": [{"block": "a"}, {"block": "b"}], "decision": None}),
    ]
    times, reviews = history_times_and_reviews(snaps)
    assert times == {0: ("t0", "t1"), 1: ("t3", "t4")}
    assert reviews == [{"block": "a", "decision": "approve", "reviewer": "r", "at": "t2"}]


# --- console API ----------------------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path):
    golden = tmp_path / "golden"
    write_set(golden, 2, seed=6, uri_prefix="s3://edp-fabric/golden")
    console = Console(tmp_path / "data", golden)
    return TestClient(create_app(console)), console


def wait(c: TestClient, run_id: str) -> dict:
    for _ in range(400):
        view = c.get(f"/api/runs/{run_id}").json()
        if not view["running"]:
            return view
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def wrap(block: Any, change) -> None:  # noqa: ANN001
    run = block.run
    block.run = lambda req: change(run, req)


def test_lineage_endpoints_on_a_sample_run(client):
    c, _ = client
    name = c.get("/api/samples").json()[0]
    run_id = c.post("/api/runs/sample", params={"name": name}).json()["run_id"]
    assert wait(c, run_id)["status"]["state"] == "completed"

    records = c.get(f"/api/runs/{run_id}/lineage").json()
    kinds = {r["item_kind"] for r in records}
    assert {"artifact", "geometry.title_block_field", "design_graph.node"} <= kinds
    assert "geometry.entity" not in kinds
    assert all(r["sources"] and r["block_version"] and r["run_id"] == run_id for r in records)
    nodes = [r for r in records if r["item_kind"] == "design_graph.node"]
    assert nodes and all(r["source_level"] == "element" and r["sources"][0]["handle"] for r in nodes)
    geometry = next(r for r in records if r["item_kind"] == "artifact" and r["artifact_kind"] == "geometry")
    assert geometry["elements_not_listed"]["entities"] > 0
    with_entities = c.get(f"/api/runs/{run_id}/lineage", params={"entities": "true"}).json()
    assert (
        sum(r["item_kind"] == "geometry.entity" for r in with_entities)
        == geometry["elements_not_listed"]["entities"]
    )

    jsonl = c.get(f"/api/runs/{run_id}/lineage.jsonl")
    assert jsonl.status_code == 200 and jsonl.headers["content-disposition"].startswith("attachment")
    lines = jsonl.text.splitlines()
    assert len(lines) == len(records) and json.loads(lines[0])["item_id"] == records[0]["item_id"]

    events = c.get(f"/api/runs/{run_id}/openlineage.json").json()
    assert len(events) == 1 + 2 * 8 + 1 and events[-1]["eventType"] == "COMPLETE"
    assert events[0]["inputs"][0]["namespace"] == "fabric://raw"

    for path in ("lineage", "lineage.jsonl", "openlineage.json"):
        assert c.get(f"/api/runs/run-nope/{path}").status_code == 404


def test_review_queue_lists_waiting_runs_newest_first(client):
    c, console = client

    def review(run, req):  # noqa: ANN001, ANN202
        return run(req).model_copy(update={"status": "needs_review"})

    wrap(console.blocks[2], review)  # block 3 stops every run for review
    names = c.get("/api/samples").json()
    first = c.post("/api/runs/sample", params={"name": names[0]}).json()["run_id"]
    wait(c, first)
    second = c.post("/api/runs/sample", params={"name": names[1]}).json()["run_id"]
    wait(c, second)
    queue = c.get("/api/review-queue").json()
    assert [q["run_id"] for q in queue] == [second, first]
    assert queue[0]["block"] == "b3_knowledge_graph" and queue[0]["filename"] == names[1]
    assert set(queue[0]) == {"run_id", "filename", "block", "flags", "started", "parent", "overrides"}
    assert all(set(f) == {"code", "message", "severity"} for q in queue for f in q["flags"])

    c.post(f"/api/runs/{first}/review", json={"decision": "approve", "reviewer": "design-lead"})
    wait(c, first)
    assert [q["run_id"] for q in c.get("/api/review-queue").json()] == [second]
    records = c.get(f"/api/runs/{first}/lineage").json()
    b3 = [r for r in records if r["block"] == "b3_knowledge_graph"]
    assert b3 and all(r["review"]["reviewer"] == "design-lead" for r in b3)
    assert c.get(f"/api/runs/{first}").json()["status"]["reviews"][0]["reviewer"] == "design-lead"


def test_report_pdf(client):
    c, console = client
    name = c.get("/api/samples").json()[0]
    run_id = c.post("/api/runs/sample", params={"name": name}).json()["run_id"]
    wait(c, run_id)
    assert c.get(f"/api/runs/{run_id}/report.pdf").status_code == 404  # no domain pack: no report
    assert c.get("/api/runs/run-nope/report.pdf").status_code == 404
    # Stand in for block 8's PDF output (its builder adds it).
    uri = console.fabric.write(run_id, "b8_report", "report.pdf", b"%PDF-1.7 test")
    loc = SourceLocator(file_id="f", version="c", confidence=1.0)
    console.catalogue.register(
        run_id, "b8_report", "t", Artifact(kind="pdf", uri=uri, schema_version="file", sources=[loc])
    )
    pdf = c.get(f"/api/runs/{run_id}/report.pdf")
    assert pdf.status_code == 200 and pdf.content == b"%PDF-1.7 test"
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["content-disposition"] == f'attachment; filename="{run_id}-report.pdf"'


def test_resume_a_run_that_stopped_mid_block(client):
    c, console = client
    crashed: list[str] = []

    def crash_once(run, req):  # noqa: ANN001, ANN202
        if not crashed:
            crashed.append(req.run_id)
            raise RuntimeError("simulated crash")
        return run(req)

    wrap(console.blocks[1], crash_once)
    name = c.get("/api/samples").json()[0]
    run_id = c.post("/api/runs/sample", params={"name": name}).json()["run_id"]
    view = wait(c, run_id)
    assert view["status"]["state"] == "stopped" and view["status"]["next"] == ["b2_interpretation"]
    assert c.get("/api/review-queue").json() == []
    assert c.post(f"/api/runs/{run_id}/resume").json() == {"run_id": run_id, "resumed": "true"}
    assert wait(c, run_id)["status"]["state"] == "completed"
    assert c.post(f"/api/runs/{run_id}/resume").status_code == 409  # completed, not stopped
    assert c.post("/api/runs/run-nope/resume").status_code == 404
