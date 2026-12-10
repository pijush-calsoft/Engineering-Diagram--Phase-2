"""End to end: a construction base-plate drawing through every real block (owner direction
2026-11-26; deck slide 85 Demo 4: drawing to editable model, simulation evidence, margin and
report). Skipped where CalculiX or Gmsh is not installed (setup guide)."""

import io
import random

import pytest
from docx import Document

from edp_b6_solvers import calculix
from edp_catalogue import Catalogue
from edp_contracts.artifacts.envelope import Envelopes
from edp_contracts.artifacts.margins import Margins
from edp_contracts.artifacts.report import Report
from edp_contracts.registry import discover_blocks
from edp_eval.synth.construction import sample_base_plate
from edp_eval.synth.dxf_writer import generate
from edp_eval.synth.parts import Hole, Plate
from edp_eval.synth.profiles import PROFILES
from edp_fabric import FabricStore
from edp_kit import InMemoryEventBus
from edp_orchestrator import Orchestrator, stub_blocks

pytestmark = pytest.mark.skipif(
    calculix.ccx_path() is None or calculix.gmsh_python() is None, reason="CalculiX or Gmsh not installed"
)


def small_base_plate_dxf() -> bytes:
    # A small plate keeps the mesh and solver run short; the sampler's rules still hold.
    sample_base_plate(random.Random(0))  # the family sampler works; this test fixes its own sizes
    holes = tuple(Hole(x, y, 22.0) for y in (50.0, 200.0) for x in (50.0, 200.0))
    part = Plate(250.0, 250.0, 25.0, holes)
    doc, _ = generate(
        PROFILES["iso"],
        "base_plate",
        0,
        1,
        part=part,
        title={"part_number": "EDP-BP-TEST", "material": "S355J2"},
    )
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode()


def test_base_plate_runs_from_drawing_to_signed_report(tmp_path, monkeypatch):
    monkeypatch.setenv("EDP_DATA_DIR", str(tmp_path))
    # No model calls from a test: a local .env with a key would send block 8's narrative to the provider.
    monkeypatch.setenv("EDP_ENV_FILE", str(tmp_path / "absent.env"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    bus = InMemoryEventBus()
    fabric = FabricStore(tmp_path / "fabric", bus)
    catalogue = Catalogue(tmp_path / "catalogue.sqlite", bus)
    real = discover_blocks()
    blocks = [real.get(b.name, b) for b in stub_blocks()]
    orch = Orchestrator(blocks, catalogue, bus, tmp_path / "cp.sqlite")
    up = fabric.ingest("bp.dxf", small_base_plate_dxf(), uploader="test")

    status = orch.start("run-bp", [up.as_artifact()], {"domain_pack": "construction"})
    # A 25 mm plate carries the illustrative load (margin above one), so block 6 records the
    # illustrative-load flag without stopping. Block 7 stops for a person only when its surrogate
    # misses AC-P5-02 or a solver spot check falls outside its band; then the run stops for sign-off.
    b6 = next(r for r in status.results if r["block"] == "b6_solvers")
    assert "ILLUSTRATIVE_LOAD" in {f["code"] for f in b6["flags"]}
    b7 = next(r for r in status.results if r["block"] == "b7_surrogate")
    assert b7["status"] in ("ok", "needs_review") and "ILLUSTRATIVE_LOAD" in {f["code"] for f in b7["flags"]}
    if status.results[-1]["block"] == "b7_surrogate":
        assert {f["code"] for f in b7["flags"] if f["severity"] == "review"} <= BLOCK7_REVIEW
        status = orch.review("run-bp", "approve", "design-lead")
    assert status.state == "awaiting_review" and status.results[-1]["block"] == "b8_report"
    assert [f["code"] for f in status.results[-1]["flags"]] == ["SIGN_OFF_REQUIRED"]
    status = orch.review("run-bp", "approve", "design-lead")
    assert status.state == "completed"

    records = {r.artifact.kind: r.artifact for r in catalogue.by_run("run-bp")}
    margins = Margins.model_validate_json(fabric.read(records["margins"].uri)).margins
    assert margins and margins[0].allowable == 345.0  # S355J2, 16 < t <= 40 mm (EN 10025-2)
    assert margins[0].load_case_row.handle == "BP-UPLIFT-ILLUSTRATIVE"
    report = Report.model_validate_json(fabric.read(records["report"].uri))
    assert report.claims and not report.unresolved_claim_ids()
    env = Envelopes.model_validate_json(fabric.read(records["envelope"].uri)).envelopes[0]
    assert env.load_case_row.handle == "BP-UPLIFT-ILLUSTRATIVE" and env.illustrative_load
    assert {p.role for p in env.points} >= {"train", "holdout", "spot_check"}
    assert all(p.solver_run_id.startswith("ccx-") and "#z_scale=" in p.model_version for p in env.points)
    assert env.variables[0].nominal == 25.0 and env.variables[0].source is not None
    assert env.surrogate is not None and env.surrogate.holdout_error is not None
    assert not next(s.text for s in report.sections if s.key == "envelope").startswith("Not computed")
    text = "\n".join(p.text for p in Document(io.BytesIO(fabric.read(records["docx"].uri))).paragraphs)
    assert "EDP-BP-TEST" in text and "DRAFT: not signed off" in text
    assert records["report"].sources[0].file_id == up.file_id  # the report traces back to the drawing


# Review flags block 7 may raise on a real solver run (surrogate error above AC-P5-02, a spot check
# outside the band, a solver run that failed twice); a person approves them like any other stop.
BLOCK7_REVIEW = {"SURROGATE_ERROR_ABOVE_TARGET", "ENVELOPE_SPOT_CHECK_OUTSIDE_BAND", "DOE_POINT_FAILED"}


def past_block7(client, run_id: str, view: dict) -> dict:
    """Approve block 7's review stop, if it made one, and wait for the run to reach the next stop."""
    last = view["status"]["results"][-1]
    if view["status"]["state"] == "awaiting_review" and last["block"] == "b7_surrogate":
        assert {f["code"] for f in last["flags"] if f["severity"] == "review"} <= BLOCK7_REVIEW
        client.post(f"/api/runs/{run_id}/review", json={"decision": "approve", "reviewer": "design lead"})
        view = wait_for(client, run_id)
    return view


def wait_for(client, run_id: str, seconds: float = 900.0) -> dict:
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        view = client.get(f"/api/runs/{run_id}").json()
        if not view["running"]:
            return view
        time.sleep(0.5)
    raise AssertionError(f"run {run_id} did not finish")


def test_console_shows_model_and_report_and_reruns_with_a_changed_thickness(tmp_path):
    # Demo 4 in the console (deck slide 85): model, margin and report on screen, then a person
    # changes the thickness and the model, simulation and report follow in a new run.
    from fastapi.testclient import TestClient

    from edp_orchestrator.server import Console, create_app

    console = Console(tmp_path / "data")
    c = TestClient(create_app(console))
    upload = {"file": ("bp.dxf", small_base_plate_dxf())}
    first = c.post("/api/runs", params={"domain_pack": "construction"}, files=upload).json()["run_id"]
    view = past_block7(c, first, wait_for(c, first))
    assert view["status"]["state"] == "awaiting_review" and view["domain_pack"] == "construction"
    assert view["status"]["results"][-1]["block"] == "b8_report"
    model = c.get(f"/api/runs/{first}/model").json()
    assert model["indices"] and model["bbox"][5] - model["bbox"][2] == pytest.approx(25.0, abs=0.01)
    docx = c.get(f"/api/runs/{first}/report.docx")
    assert docx.status_code == 200 and docx.content[:2] == b"PK"

    assert c.post(f"/api/runs/{first}/rerun", json={"overrides": {"length": 300}}).status_code == 422
    assert c.post("/api/runs/run-none/rerun", json={"overrides": {"thickness": 12}}).status_code == 404
    second = c.post(f"/api/runs/{first}/rerun", json={"overrides": {"thickness": 12}}).json()["run_id"]
    view = wait_for(c, second)
    assert view["parent"] == first and view["overrides"] == {"thickness": 12.0}
    # A 12 mm plate does not carry the illustrative load: block 6 stops for a person first.
    b6 = view["status"]["results"][-1]
    assert b6["block"] == "b6_solvers" and "MARGIN_BELOW_ONE" in {f["code"] for f in b6["flags"]}
    c.post(f"/api/runs/{second}/review", json={"decision": "approve", "reviewer": "design lead"})
    view = past_block7(c, second, wait_for(c, second))
    assert view["status"]["results"][-1]["block"] == "b8_report"
    assert view["status"]["state"] == "awaiting_review"  # report written, fact check passed
    model = c.get(f"/api/runs/{second}/model").json()
    assert model["bbox"][5] - model["bbox"][2] == pytest.approx(12.0, abs=0.01)
    kinds = {a["kind"]: a["uri"] for a in view["artifacts"] if a["uri"].startswith("fabric://")}
    margins = c.get("/api/artifact", params={"uri": kinds["margins"]}).json()["margins"]
    assert margins[0]["allowable"] == 355.0  # S355J2, t <= 16 mm: the yield band follows the change
    report = Report.model_validate(c.get("/api/artifact", params={"uri": kinds["report"]}).json())
    inputs = next(s.text for s in report.sections if s.key == "inputs")
    assert (
        "Length and width read from the drawing's dimensions; "
        "thickness set to 12 mm for this run, where the drawing says 25 mm"
    ) in inputs
    assert any(c.run_store_ref == "run_params:/overrides/thickness" for c in report.claims)
    flags_text = next(s.text for s in report.sections if s.key == "flags")
    assert "must be revised" in flags_text
    runs = {r["run_id"]: r for r in c.get("/api/runs").json()}
    assert runs[second]["parent"] == first and runs[first]["overrides"] == {}


def test_reading_review_corrects_a_value_before_the_model_and_a_rerun_keeps_it(tmp_path):
    # Deck SD-2 (slide 70): a person confirms the readings first; a correction "adds a line to the
    # spec" and the source drawing is never changed (edp_kit.readings).
    from fastapi.testclient import TestClient

    from edp_orchestrator.server import Console, create_app

    console = Console(tmp_path / "data")
    c = TestClient(create_app(console))
    upload = {"file": ("bp.dxf", small_base_plate_dxf())}
    params = {"domain_pack": "construction", "review_readings": "true"}
    first = c.post("/api/runs", params=params, files=upload).json()["run_id"]
    view = wait_for(c, first)
    stop = view["status"]["results"][-1]
    assert view["status"]["state"] == "awaiting_review" and stop["block"] == "b2_interpretation"
    assert "READING_REVIEW" in {f["code"] for f in stop["flags"]}
    assert "confidence" in next(iter(stop["metrics"].values()))
    graph_uri = next(a["uri"] for a in view["artifacts"] if a["kind"] == "design_graph")
    graph = c.get("/api/artifact", params={"uri": graph_uri}).json()
    hole = next(n["id"] for n in graph["nodes"] if n["id"].endswith(".diameter"))

    def review(body: dict) -> int:
        return c.post(f"/api/runs/{first}/review", json={"reviewer": "design lead", **body}).status_code

    assert review({"decision": "approve", "corrections": {"hole1": 24}}) == 422  # a feature, not a value
    assert review({"decision": "approve", "corrections": {hole: -1}}) == 422
    assert review({"decision": "approve", "block": "b2_interpretation", "corrections": {hole: 24}}) == 200
    view = past_block7(c, first, wait_for(c, first))
    assert view["status"]["results"][-1]["block"] == "b8_report"
    assert view["status"]["state"] == "awaiting_review"  # report written, fact check passed
    entry = next(r for r in view["status"]["reviews"] if r["block"] == "b2_interpretation")
    assert entry["corrections"] == [{"id": hole, "from": 22.0, "to": 24.0, "unit": "mm"}]

    kinds: dict[str, list[str]] = {}
    for a in view["artifacts"]:
        kinds.setdefault(a["kind"], []).append(a["uri"])
    read, reviewed = (c.get("/api/artifact", params={"uri": u}).json() for u in kinds["design_graph"])
    assert next(n for n in read["nodes"] if n["id"] == hole)["attributes"]["value"] == 22.0  # kept as read
    assert next(n for n in reviewed["nodes"] if n["id"] == hole)["attributes"]["corrected_from"] == 22.0
    script = c.get("/api/artifact", params={"uri": kinds["cad_script"][0]}).json()
    diameters = {p["value"] for p in script["parameters"] if p["name"].endswith("diameter")}
    assert 24.0 in diameters  # block 4 built the model from the reviewed graph
    report = Report.model_validate(c.get("/api/artifact", params={"uri": kinds["report"][0]}).json())
    inputs = next(s.text for s in report.sections if s.key == "inputs")
    assert f"Corrected at the reading review: {hole} read as 22 mm, set to 24 mm by design lead." in inputs
    feature = hole.split(".")[0]
    others = sorted(n["id"].split(".")[0] for n in graph["nodes"] if n["id"].endswith(".diameter"))
    others.remove(feature)
    # One corrected hole no longer shares the others' diameter: the text says each.
    assert f"{feature}, diameter 24 mm; {', '.join(others)}, diameter 22 mm." in inputs
    assert "corrected by a person" in next(s.text for s in report.sections if s.key == "flags")

    second = c.post(f"/api/runs/{first}/rerun", json={"overrides": {"thickness": 30}}).json()["run_id"]
    view = wait_for(c, second)
    b2 = next(r for r in view["status"]["results"] if r["block"] == "b2_interpretation")
    assert b2["status"] == "ok" and "READING_CORRECTED" in {f["code"] for f in b2["flags"]}
    uri = next(a["uri"] for a in view["artifacts"] if a["kind"] == "cad_script")
    script = c.get("/api/artifact", params={"uri": uri}).json()
    assert 24.0 in {p["value"] for p in script["parameters"] if p["name"].endswith("diameter")}


def test_reading_review_adds_removes_and_changes_features_and_a_rerun_keeps_them(tmp_path):
    # Reading review: a feature read in error is removed, one read as the wrong type is changed, and
    # a missed one is added from the entities a person picks on the drawing (edp_kit.readings).
    from fastapi.testclient import TestClient

    from edp_orchestrator.server import Console, create_app

    console = Console(tmp_path / "data")
    c = TestClient(create_app(console))
    upload = {"file": ("bp.dxf", small_base_plate_dxf())}
    params = {"domain_pack": "construction", "review_readings": "true"}
    first = c.post("/api/runs", params=params, files=upload).json()["run_id"]
    view = wait_for(c, first)
    graph_uri = next(a["uri"] for a in view["artifacts"] if a["kind"] == "design_graph")
    graph = c.get("/api/artifact", params={"uri": graph_uri}).json()
    holes = sorted(n["id"] for n in graph["nodes"] if n["kind"] == "feature")
    gone, retyped, kept = holes[0], holes[1], holes[2:]
    circle = next(n for n in graph["nodes"] if n["id"] == gone)["sources"][0]["handle"]
    edits = [
        {"action": "remove", "id": gone},
        {"action": "retype", "id": retyped, "type": "slot", "values": {"length": 60, "width": 24}},
        {"action": "add", "type": "hole", "values": {"diameter": 18, "x": 50, "y": 50}, "handles": [circle]},
    ]

    def review(body: dict) -> int:
        return c.post(f"/api/runs/{first}/review", json={"reviewer": "design lead", **body}).status_code

    assert (
        review(
            {
                "decision": "approve",
                "features": [
                    {
                        "action": "add",
                        "type": "hole",
                        "values": {"diameter": 18, "x": 1, "y": 1},
                        "handles": [circle],
                    }
                ],
            }
        )
        == 422
    )  # already read
    assert (
        review(
            {
                "decision": "approve",
                "features": [
                    {
                        "action": "add",
                        "type": "hole",
                        "values": {"diameter": 18, "x": 1, "y": 1},
                        "handles": ["nope"],
                    }
                ],
            }
        )
        == 422
    )
    assert review({"decision": "approve", "features": edits, "corrections": {f"{gone}.diameter": 20}}) == 422
    assert review({"decision": "approve", "block": "b2_interpretation", "features": edits}) == 200
    view = wait_for(c, first)
    entry = next(r for r in view["status"]["reviews"] if r["block"] == "b2_interpretation")
    added = f"hole{len(holes) + 1}"
    assert [e["result"] for e in entry["features"]] == [gone, "slot1", added]
    script_uri = next(a["uri"] for a in view["artifacts"] if a["kind"] == "cad_script")
    script = c.get("/api/artifact", params={"uri": script_uri}).json()
    names = {p["name"]: p for p in script["parameters"]}
    assert {f"{h}_diameter" for h in (*kept, added)} <= set(names) and f"{gone}_diameter" not in names
    assert (
        names[f"{added}_diameter"]["value"] == 18.0
        and names[f"{added}_diameter"]["source"]["handle"] == circle
    )
    assert names["slot_length"]["value"] == 60.0 and "slot2D" in script["code"]

    second = c.post(f"/api/runs/{first}/rerun", json={"overrides": {"thickness": 30}}).json()["run_id"]
    view = wait_for(c, second)
    b2 = next(r for r in view["status"]["results"] if r["block"] == "b2_interpretation")
    codes = [f["code"] for f in b2["flags"] if f["code"].startswith("READING_FEATURE")]
    assert b2["status"] == "ok" and codes == [
        "READING_FEATURE_REMOVED",
        "READING_FEATURE_CHANGED",
        "READING_FEATURE_ADDED",
    ]
    uri = next(a["uri"] for a in view["artifacts"] if a["kind"] == "cad_script")
    names = {p["name"] for p in c.get("/api/artifact", params={"uri": uri}).json()["parameters"]}
    assert f"{added}_diameter" in names and f"{gone}_diameter" not in names and "slot_length" in names
