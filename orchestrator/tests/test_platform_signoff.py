"""Locked signed report copies (deck slide 77 "Signed copies are locked"; OD-61, OD-77).

Blocks 1 to 7 are stubs, except block 6, which writes a margins file to the Fabric so the manifest
hashes a real input. Block 8 is a test block that writes a fixed report with the real block 8
writers and asks for sign-off; its signed copy is rendered by the real ``InsightReport.render_signed``
(no CalculiX). The report's numbers are test inputs, not plan values.
"""

import hashlib
import io
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest
from docx import Document
from fastapi.testclient import TestClient

from edp_b8_report import InsightReport
from edp_b8_report.docx_writer import to_docx
from edp_b8_report.pdf_writer import to_pdf
from edp_catalogue import Catalogue
from edp_catalogue.lineage import lineage_records
from edp_contracts import Artifact, BlockRequest, BlockResult, Flag
from edp_contracts.artifacts.report import NumericClaim, Report, ReportSection
from edp_eval.synth.dxf_writer import generate
from edp_eval.synth.profiles import PROFILES
from edp_fabric import FabricStore
from edp_kit import InMemoryEventBus
from edp_orchestrator import Orchestrator, stub_blocks
from edp_orchestrator.audit import run_lineage
from edp_orchestrator.server import Console, create_app
from edp_orchestrator.signoff import SIGNED_KINDS, SignOff, SignOffError

REVIEWER = "design-lead"
META = {
    "part": "EDP-TEST-1",
    "revision": "A",
    "domain_pack": "construction",
    "materials_sha256": "a" * 64,
    "load_cases_sha256": "b" * 64,
}


def _dxf() -> bytes:
    doc, _ = generate(PROFILES["asme"], "bracket", 3, seed=5)
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _sources(req: BlockRequest) -> list:
    out: list = []
    for a in req.inputs:
        out.extend(s for s in a.sources if s not in out)
    return out


class MarginsBlock:
    """Block 6 stand-in: writes a margins JSON to the Fabric (a real, hashable input of block 8)."""

    name = "b6_solvers"
    version = "0.0.0-test"
    accepts = {"step"}
    produces = {"margins"}

    def __init__(self, fabric: FabricStore) -> None:
        self.fabric = fabric

    def run(self, req: BlockRequest) -> BlockResult:
        uri = self.fabric.write(req.run_id, self.name, "margins.json", json.dumps({"margins": []}).encode())
        art = Artifact(kind="margins", uri=uri, schema_version="test", sources=_sources(req))
        return BlockResult(run_id=req.run_id, status="ok", outputs=[art])


class ReportBlock:
    """Block 8 stand-in: a fixed report written with the real block 8 writers, then sign-off.
    ``render_signed`` is the real block 8 function."""

    name = "b8_report"
    version = "0.1.0-test"
    accepts = {"margins", "solver_runs", "design_graph", "geometry", "envelope"}
    produces = {"report", "docx", "pdf"}

    def __init__(self, fabric: FabricStore) -> None:
        self.fabric = fabric
        self.calls: list[str] = []

    def run(self, req: BlockRequest) -> BlockResult:
        self.calls.append(req.run_id)
        report = Report(
            run_id=req.run_id,
            format="docx",
            sections=[ReportSection(key="summary", text="Margin 2 for load case LC-1.", claim_ids=["m"])],
            claims=[NumericClaim(id="m", value=2.0, run_store_ref="margins:/margins/0/margin")],
        )
        src = _sources(req)
        w = self.fabric.write
        outs = [
            Artifact(
                kind="report",
                uri=w(req.run_id, self.name, "report.json", report.model_dump_json().encode()),
                schema_version="0.1.0",
                sources=src,
            ),
            Artifact(
                kind="docx",
                uri=w(req.run_id, self.name, "report.docx", to_docx(report, META)),
                schema_version="file",
                sources=src,
            ),
            Artifact(
                kind="pdf",
                uri=w(req.run_id, self.name, "report.pdf", to_pdf(report, META)),
                schema_version="file",
                sources=src,
            ),
        ]
        flag = Flag(code="SIGN_OFF_REQUIRED", message="draft until approved", severity="review")
        return BlockResult(
            run_id=req.run_id,
            status="needs_review",
            outputs=outs,
            flags=[flag],
            metrics={"document_meta": META},
        )

    def render_signed(self, report_json: bytes, meta: dict[str, Any], reviewer: str, date: str):  # noqa: ANN201
        return InsightReport(store=self.fabric).render_signed(report_json, meta, reviewer, date)


def pipeline(fabric: FabricStore) -> list:
    blocks: list = stub_blocks()
    blocks[5] = MarginsBlock(fabric)
    blocks[7] = ReportBlock(fabric)
    return blocks


class Env:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bus = InMemoryEventBus()
        self.fabric = FabricStore(root / "fabric", self.bus)
        self.catalogue = Catalogue(root / "catalogue.sqlite", self.bus)
        self.signoff = SignOff(self.fabric, self.catalogue)
        self.blocks = pipeline(self.fabric)
        self.art = self.fabric.ingest("bracket.dxf", _dxf(), uploader="engineer").as_artifact()

    def orchestrator(self) -> Orchestrator:
        return Orchestrator(
            self.blocks, self.catalogue, self.bus, self.root / "checkpoints.sqlite", signer=self.signoff
        )

    def signed_files(self, run_id: str) -> dict[str, set[str]]:
        """Signed file name -> the distinct contents (SHA-256) stored under it. Every Fabric write
        is a new commit holding copies of the run's earlier files, so a name appears in several
        commit folders; a locked copy has one content."""
        folder = self.root / "fabric" / "cleaned" / f"run-{run_id}"
        out: dict[str, set[str]] = {}
        for p in folder.glob("*/b8_report.signed.*"):
            out.setdefault(p.name, set()).add(hashlib.sha256(p.read_bytes()).hexdigest())
        return out


def pdf_text(data: bytes) -> str:
    doc = pdfium.PdfDocument(data)
    return re.sub(r"\s+", " ", " ".join(doc[i].get_textpage().get_text_range() for i in range(len(doc))))


def docx_text(data: bytes) -> str:
    return "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)


@pytest.fixture()
def env(tmp_path):
    return Env(tmp_path)


def test_approving_sign_off_writes_the_signed_copy_once(env):
    orch = env.orchestrator()
    assert orch.start("r", [env.art]).state == "awaiting_review"
    assert env.signoff.signed("r") is None and not env.signoff.is_signed("r")
    done = orch.review("r", "approve", REVIEWER, block="b8_report")
    assert done.state == "completed"

    record = env.signoff.signed("r")
    assert record is not None
    m = record.manifest
    today = datetime.now(UTC).date().isoformat()
    assert m.run_id == "r" and m.reviewer == REVIEWER and m.signed_at.startswith(today)
    assert m.status_line.startswith(f"Signed off by {REVIEWER} on {today}.")
    assert m.draft_docx is not None and m.draft_pdf is not None
    margins = [c for c in m.cited_inputs if c.kind == "margins"]
    assert len(margins) == 1 and margins[0].sha256 and margins[0].uri.startswith("fabric://")
    assert all(c.sha256 is None for c in m.cited_inputs if c.kind != "margins")  # stub placeholders
    assert m.domain_pack == {k: META[k] for k in ("domain_pack", "materials_sha256", "load_cases_sha256")}

    # The signed line replaces the draft line in both documents.
    pdf, docx = env.signoff.signed_file("r", "pdf"), env.signoff.signed_file("r", "docx")
    assert pdf is not None and docx is not None
    for text in (pdf_text(pdf), docx_text(docx)):
        assert f"Signed off by {REVIEWER} on {today}." in text and "DRAFT" not in text
    assert "DRAFT: not signed off" in docx_text(env.fabric.read(m.draft_docx.uri))

    # Recorded in the checkpoint, the Catalogue and the lineage export.
    assert done.reviews[-1]["signed"] == {
        "manifest_uri": record.manifest_uri,
        "manifest_sha256": record.manifest_sha256,
    }
    assert set(env.signoff.records("r")) == set(SIGNED_KINDS)
    lineage = lineage_records(env.catalogue, run_lineage(orch, "r"))
    signed_rows = [x for x in lineage if x["artifact_kind"] in SIGNED_KINDS and x["pointer"] == ""]
    assert len(signed_rows) == 3
    assert all(
        x["review"]["decision"] == "approve" and x["review"]["reviewer"] == REVIEWER for x in signed_rows
    )
    assert all(x["sources"] for x in signed_rows)  # the report's source locators
    files = env.signed_files("r")
    assert len(files) == 3 and all(len(v) == 1 for v in files.values())

    check = env.signoff.verify("r", done.reviews[-1]["signed"]["manifest_sha256"])
    assert check.signed and check.intact and check.problems == []
    assert {c.item for c in check.checks} >= {
        "manifest",
        "report",
        "signed docx",
        "signed pdf",
        "input margins",
    }


def test_a_second_sign_off_and_a_rerun_into_the_same_run_id_are_refused(env):
    orch = env.orchestrator()
    orch.start("r", [env.art])
    done = orch.review("r", "approve", REVIEWER)
    before = env.signed_files("r")
    manifest = env.signoff.signed("r")

    with pytest.raises(ValueError, match="not waiting for review"):
        orch.review("r", "approve", "another-role")
    # Called directly (a queued request, a second process), the lock still holds.
    values = orch.app.get_state(Orchestrator._config("r")).values
    with pytest.raises(SignOffError, match="locked"):
        env.signoff.sign("r", values, env.blocks, "another-role", "2026-01-01T00:00:00+00:00")
    # A new run under the same id is refused, even with a fresh checkpoint store.
    fresh = Orchestrator(env.blocks, env.catalogue, env.bus, env.root / "other_cp.sqlite", signer=env.signoff)
    with pytest.raises(ValueError, match="locked signed report"):
        fresh.start("r", [env.art])
    # ... and even when the Catalogue is lost: the Fabric still holds the manifest.
    lost = SignOff(env.fabric, Catalogue(env.root / "empty.sqlite"))
    assert lost.is_signed("r")

    assert env.signed_files("r") == before and env.signoff.signed("r") == manifest
    assert len(env.blocks[7].calls) == 1 and done.reviews[-1]["reviewer"] == REVIEWER


def test_tampering_is_detected(env):
    orch = env.orchestrator()
    orch.start("r", [env.art])
    recorded = orch.review("r", "approve", REVIEWER).reviews[-1]["signed"]["manifest_sha256"]
    m = env.signoff.signed("r").manifest

    env.fabric.resolve(m.pdf.uri).write_bytes(b"%PDF-1.7 changed")
    margins = next(c for c in m.cited_inputs if c.kind == "margins")
    env.fabric.resolve(margins.uri).write_bytes(b'{"margins": [1]}')
    check = env.signoff.verify("r", recorded)
    assert check.signed and not check.intact
    bad = {c.item for c in check.checks if not c.ok}
    assert bad == {"signed pdf", "input margins"}
    with pytest.raises(SignOffError, match="does not match"):
        env.signoff.signed_file("r", "pdf")
    assert env.signoff.signed_file("r", "docx") is not None  # unchanged

    # A changed manifest no longer matches the hash kept in the checkpoint.
    path = env.fabric.resolve(env.signoff.signed("r").manifest_uri)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["reviewer"] = "someone-else"
    path.write_text(json.dumps(doc), encoding="utf-8")
    check = env.signoff.verify("r", recorded)
    assert any(c.item == "manifest" and not c.ok for c in check.checks)


def test_rejection_writes_nothing_signed(env):
    orch = env.orchestrator()
    orch.start("r", [env.art])
    assert orch.review("r", "reject", REVIEWER).state == "rejected"
    assert env.signoff.records("r") == {} and env.signoff.signed("r") is None
    assert env.signed_files("r") == {} and not env.signoff.is_signed("r")
    assert not env.signoff.verify("r").signed


def test_a_failed_sign_off_records_no_decision(env):
    orch = env.orchestrator()
    orch.start("r", [env.art])
    with pytest.raises(SignOffError, match="reviewer"):
        orch.review("r", "approve", "   ")
    status = orch.status("r")
    assert status.state == "awaiting_review" and status.reviews == []
    assert env.signed_files("r") == {}


def test_stub_block_8_is_approved_without_a_signed_copy(tmp_path):
    # The stub has no SIGN_OFF_REQUIRED flag and no renderer: approval works as before, nothing is signed.
    env = Env(tmp_path)
    blocks = stub_blocks()
    blocks[7].status = "needs_review"
    orch = Orchestrator(blocks, env.catalogue, env.bus, tmp_path / "cp.sqlite", signer=env.signoff)
    orch.start("r", [env.art])
    assert orch.review("r", "approve", REVIEWER).state == "completed"
    assert env.signoff.records("r") == {}


# --- console API ------------------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path):
    con = Console(tmp_path / "data", None)
    con.blocks = pipeline(con.fabric)
    con.orchestrator = Orchestrator(
        con.blocks, con.catalogue, con.bus, tmp_path / "data" / "test_cp.sqlite", signer=con.signoff
    )
    return TestClient(create_app(con)), con


def wait(c: TestClient, run_id: str) -> dict:
    for _ in range(1000):
        view = c.get(f"/api/runs/{run_id}").json()
        if not view["running"]:
            return view
        time.sleep(0.02)
    raise AssertionError("run did not finish")


ENDPOINTS = ("signed", "signed/verify", "signed.pdf", "signed.docx")


def test_signed_endpoints(client):
    c, con = client
    run_id = con.start("bracket.dxf", _dxf(), data_class="synthetic").run_id
    view = wait(c, run_id)
    assert view["status"]["state"] == "awaiting_review"
    for path in ENDPOINTS:
        assert c.get(f"/api/runs/{run_id}/{path}").status_code == 404
    assert c.get("/api/runs/run-none/signed").status_code == 404
    r = c.post(
        f"/api/runs/{run_id}/review", json={"decision": "approve", "reviewer": " ", "block": "b8_report"}
    )
    assert r.status_code == 422

    r = c.post(
        f"/api/runs/{run_id}/review", json={"decision": "approve", "reviewer": REVIEWER, "block": "b8_report"}
    )
    assert r.status_code == 200
    view = wait(c, run_id)
    assert view["status"]["state"] == "completed"
    assert {a["kind"] for a in view["artifacts"]} >= set(SIGNED_KINDS)

    signed = c.get(f"/api/runs/{run_id}/signed").json()
    assert signed["manifest"]["reviewer"] == REVIEWER and len(signed["manifest_sha256"]) == 64
    verify = c.get(f"/api/runs/{run_id}/signed/verify").json()
    assert verify["intact"] is True and any(x["item"] == "manifest" for x in verify["checks"])
    pdf = c.get(f"/api/runs/{run_id}/signed.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert f"Signed off by {REVIEWER}" in pdf_text(pdf.content)
    assert c.get(f"/api/runs/{run_id}/signed.docx").status_code == 200
    # The draft stays as it was.
    assert "DRAFT: not signed off" in docx_text(c.get(f"/api/runs/{run_id}/report.docx").content)

    again = c.post(
        f"/api/runs/{run_id}/review", json={"decision": "approve", "reviewer": "x", "block": "b8_report"}
    )
    assert again.status_code == 409

    con.fabric.resolve(signed["manifest"]["docx"]["uri"]).write_bytes(b"changed")
    assert c.get(f"/api/runs/{run_id}/signed.docx").status_code == 409
    verify = c.get(f"/api/runs/{run_id}/signed/verify").json()
    assert verify["intact"] is False and verify["problems"] == ["signed docx: hash differs (changed)"]


def test_rejected_run_has_no_signed_endpoints(client):
    c, con = client
    run_id = con.start("bracket.dxf", _dxf(), data_class="synthetic").run_id
    wait(c, run_id)
    r = c.post(
        f"/api/runs/{run_id}/review", json={"decision": "reject", "reviewer": REVIEWER, "block": "b8_report"}
    )
    assert r.status_code == 200
    assert wait(c, run_id)["status"]["state"] == "rejected"
    for path in ENDPOINTS:
        assert c.get(f"/api/runs/{run_id}/{path}").status_code == 404


def test_a_manifest_rewritten_to_match_a_changed_copy_is_not_served(env):
    """Changing the signed DOCX and rewriting the manifest with its new hash keeps the manifest
    self-consistent; the hash kept in the checkpoint still catches it."""
    orch = env.orchestrator()
    orch.start("r", [env.art])
    recorded = orch.review("r", "approve", REVIEWER).reviews[-1]["signed"]["manifest_sha256"]
    record = env.signoff.signed("r")
    env.fabric.resolve(record.manifest.docx.uri).write_bytes(b"changed")
    doc = json.loads(env.fabric.read(record.manifest_uri))
    doc["docx"]["sha256"] = hashlib.sha256(b"changed").hexdigest()
    env.fabric.resolve(record.manifest_uri).write_text(json.dumps(doc), encoding="utf-8")

    assert env.signoff.signed_file("r", "docx") == b"changed"  # the manifest alone is fooled
    with pytest.raises(SignOffError, match="checkpoint"):
        env.signoff.signed_file("r", "docx", recorded)
    assert orch.signed_record("r")["manifest_sha256"] == recorded


def test_lost_catalogue_still_locks_a_run_id_with_non_ascii_letters(env):
    orch = env.orchestrator()
    orch.start("run-é", [env.art])
    orch.review("run-é", "approve", REVIEWER)
    assert SignOff(env.fabric, Catalogue(env.root / "empty.sqlite")).is_signed("run-é")


def test_endpoints_with_a_rewritten_or_unreadable_manifest(client):
    c, con = client
    run_id = con.start("bracket.dxf", _dxf(), data_class="synthetic").run_id
    wait(c, run_id)
    c.post(
        f"/api/runs/{run_id}/review", json={"decision": "approve", "reviewer": REVIEWER, "block": "b8_report"}
    )
    assert wait(c, run_id)["status"]["state"] == "completed"
    signed = c.get(f"/api/runs/{run_id}/signed").json()
    path = con.fabric.resolve(signed["manifest_uri"])

    # Rewritten consistently with a changed DOCX: the copy is refused.
    con.fabric.resolve(signed["manifest"]["docx"]["uri"]).write_bytes(b"changed")
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["docx"]["sha256"] = hashlib.sha256(b"changed").hexdigest()
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert c.get(f"/api/runs/{run_id}/signed.docx").status_code == 409

    # Not a manifest at all: no 500, and verify still answers.
    path.write_text("not json", encoding="utf-8")
    assert c.get(f"/api/runs/{run_id}/signed").status_code == 409
    assert c.get(f"/api/runs/{run_id}/signed.pdf").status_code == 409
    verify = c.get(f"/api/runs/{run_id}/signed/verify")
    assert verify.status_code == 200 and verify.json()["intact"] is False
