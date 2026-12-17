import json
import time
from collections import Counter
from typing import Any

import pytest
from fastapi.testclient import TestClient

from edp_floorplan.structure import navier
from edp_gateway import Gateway, GatewayConfig
from edp_gateway.backend import Reply
from edp_gateway.redact import Redaction
from edp_orchestrator.server import Console, create_app

FLAT = {
    "name": "2-bed flat",
    "footprint_width_m": 12,
    "footprint_depth_m": 9,
    "rooms": [
        {"name": "Living", "type": "living", "area_m2": 22},
        {"name": "Kitchen", "type": "kitchen", "area_m2": 10},
        {"name": "Bedroom 1", "type": "bedroom", "area_m2": 13},
        {"name": "Bedroom 2", "type": "bedroom", "area_m2": 10},
        {"name": "Bathroom", "type": "bathroom", "area_m2": 5},
    ],
    "assumptions": ["footprint 12 x 9 m chosen to fit the rooms"],
}


class Scripted:
    def __init__(self) -> None:
        self.replies: list[dict] = []
        self.sent: list[list[dict[str, Any]]] = []

    def complete(self, model: str, messages: list[dict[str, Any]], **options: Any) -> Reply:
        self.sent.append(messages)
        return Reply(json.dumps(self.replies.pop(0)), model, 100, 40, 0.002, "test")

    def embed(self, model: str, texts: list[str], **options: Any) -> Any:
        raise NotImplementedError


@pytest.fixture()
def env(tmp_path):
    model = Scripted()
    cfg = GatewayConfig(
        api_key="k",
        provider="openai",
        models={"text": "m"},
        embedding_model=None,
        budget_usd=None,
        redact_terms=(),
        timeout_s=None,
        max_retries=None,
        data_dir=tmp_path / "gw",
    )
    gw = Gateway(cfg, backend=model, pii=lambda text: Redaction(text=text, kinds=Counter()))
    console = Console(tmp_path / "data", gateway=gw)
    thin_plate(console)
    return TestClient(create_app(console)), console, model


def thin_plate(console: Console) -> None:
    """The slab check uses the thin-plate solution instead of CalculiX, to keep the test quick."""
    slab = next(b for b in console.plan_blocks if b.name == "fp_structure")
    slab._solve = lambda a, b, h, q, s: (navier(a, b, h, q, s.E, s.nu), 1, "test")  # type: ignore[attr-defined]


def wait(c: TestClient, run_id: str) -> dict:
    for _ in range(1200):
        view = c.get(f"/api/runs/{run_id}").json()
        if not view["running"]:
            return view
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_floor_plan_pipeline_is_listed(env):
    c, _, _ = env
    blocks = c.get("/api/blocks").json()
    plan_blocks = [b["name"] for b in blocks if b["pipeline"] == "floor_plan"]
    assert plan_blocks == ["fp_design", "fp_checks", "fp_structure", "fp_space", "fp_verify", "fp_report"]
    assert sum(1 for b in blocks if b["pipeline"] == "drawing") == 8


def test_chat_creates_a_plan_then_an_edit_is_a_new_run(env, tmp_path):
    c, console, model = env
    model.replies.append({"reply": "Here is a 2-bed flat.", "brief": FLAT})
    first = c.post("/api/designs/chat", json={"message": "a 2-bed flat"}).json()
    assert first["run_id"] and first["assumptions"] == FLAT["assumptions"] and first["cost_usd"] > 0
    view = wait(c, first["run_id"])
    # Assumptions the chat made stop the run for a person's review.
    assert view["pipeline"] == "floor_plan" and view["status"]["state"] == "awaiting_review"
    assert view["design"]["request"] == "a 2-bed flat"
    kinds = {a["kind"]: a["uri"] for a in view["artifacts"]}
    assert {"floor_plan", "dxf", "plan_model"} <= set(kinds)
    plan = c.get("/api/artifact", params={"uri": kinds["floor_plan"]}).json()
    assert {r["name"] for r in plan["rooms"]} >= {"Living", "Kitchen", "Hall"}
    model_mesh = c.get(f"/api/runs/{first['run_id']}/model").json()
    assert model_mesh["positions"] and model_mesh["bbox"][3] == 12000.0
    dxf = c.get(f"/api/runs/{first['run_id']}/plan.dxf")
    assert dxf.status_code == 200 and b"A-WALL" in dxf.content
    runs = {r["run_id"]: r for r in c.get("/api/runs").json()}
    assert runs[first["run_id"]]["kind"] == "floor_plan" and runs[first["run_id"]]["filename"] == "2-bed flat"
    assert runs[first["run_id"]]["data_class"] == "client"

    # The design review stop is approved like any other; the checks run and the report stops for sign-off.
    ok = c.post(f"/api/runs/{first['run_id']}/review", json={"decision": "approve", "reviewer": "architect"})
    assert ok.status_code == 200
    view = wait(c, first["run_id"])
    blocks_run = [r["block"] for r in view["status"]["results"]]
    assert blocks_run == ["fp_design", "fp_checks", "fp_structure", "fp_space", "fp_verify", "fp_report"]
    assert view["status"]["state"] == "awaiting_review"
    assert view["status"]["results"][-1]["flags"][0]["code"] == "SIGN_OFF_REQUIRED"
    kinds = {a["kind"] for a in view["artifacts"]}
    assert {"plan_checks", "slab_checks", "verification", "report", "docx", "pdf"} <= kinds
    assert c.get(f"/api/runs/{first['run_id']}/report.pdf").content[:4] == b"%PDF"
    assert c.get(f"/api/runs/{first['run_id']}/signed").status_code == 404
    signed = c.post(
        f"/api/runs/{first['run_id']}/review", json={"decision": "approve", "reviewer": "structural engineer"}
    )
    assert signed.status_code == 200 and wait(c, first["run_id"])["status"]["state"] == "completed"
    record = c.get(f"/api/runs/{first['run_id']}/signed").json()
    manifest = record["manifest"]
    assert manifest["block"] == "fp_report" and manifest["reviewer"] == "structural engineer"
    assert c.get(f"/api/runs/{first['run_id']}/signed/verify").json()["intact"] is True
    assert c.get(f"/api/runs/{first['run_id']}/signed.pdf").content[:4] == b"%PDF"

    edited = json.loads(json.dumps(FLAT))
    edited["rooms"][1]["width_m"] = 4.0
    model.replies.append({"reply": "Kitchen 4 m wide.", "brief": edited, "changes": ["Kitchen width 4 m"]})
    second = c.post(
        "/api/designs/chat",
        json={"message": "make the kitchen 4 m wide", "run_id": first["run_id"], "history": []},
    ).json()
    assert second["run_id"] != first["run_id"] and second["changes"] == ["Kitchen width 4 m"]
    data = next(p["text"] for p in model.sent[-1][-1]["content"] if "Current brief" in p["text"])
    assert '"Kitchen"' in data  # the current brief went to the model as data
    view2 = wait(c, second["run_id"])
    assert view2["parent"] == first["run_id"]
    uri2 = {a["kind"]: a["uri"] for a in view2["artifacts"]}["floor_plan"]
    plan2 = c.get("/api/artifact", params={"uri": uri2})
    kitchen = next(r for r in plan2.json()["rooms"] if r["name"] == "Kitchen")
    xs = [p[0] for p in kitchen["polygon"]]
    assert max(xs) - min(xs) == pytest.approx(4000.0)
    # The new plan was checked against what the first meant to keep (stage D4): the kitchen's width changed
    # because it was asked for.
    first_intent = {a["kind"]: a["uri"] for a in view["artifacts"]}["design_intent"]
    intent_uri2 = {a["kind"]: a["uri"] for a in view2["artifacts"]}["design_intent"]
    intent2 = c.get("/api/artifact", params={"uri": intent_uri2}).json()
    assert intent2["previous_uri"] == first_intent
    verdicts = {ch["intent"]: ch["verdict"] for ch in intent2["changes"]}
    assert verdicts["width:Kitchen@0"] == "new" and verdicts["exists:Kitchen@0"] == "kept"
    history = c.get(f"/api/runs/{second['run_id']}/design").json()
    assert [t["request"] for t in history] == ["a 2-bed flat", "make the kitchen 4 m wide"]
    # The first plan is unchanged and both survive a restart.
    restarted = Console(tmp_path / "data", gateway=console.gateway())
    c2 = TestClient(create_app(restarted))
    assert c2.get(f"/api/runs/{first['run_id']}").json()["status"]["state"] == "completed"
    assert c2.get(f"/api/runs/{second['run_id']}/design").json()[1]["changes"] == ["Kitchen width 4 m"]


def test_questions_and_impossible_designs_start_no_run(env):
    c, console, model = env
    model.replies.append({"reply": "How many bedrooms?", "brief": None, "questions": ["How many bedrooms?"]})
    asked = c.post("/api/designs/chat", json={"message": "a house"}).json()
    assert asked["run_id"] is None and asked["questions"] == ["How many bedrooms?"]
    tiny = dict(FLAT, footprint_depth_m=4)
    model.replies += [{"reply": "x", "brief": tiny}, {"reply": "y", "brief": tiny}]
    refused = c.post("/api/designs/chat", json={"message": "4 m deep"}).json()
    assert refused["run_id"] is None and refused["problems"] and "deep" in refused["problems"][0]
    assert c.get("/api/runs").json() == []


def test_design_chat_errors(env, tmp_path):
    c, console, _ = env
    assert c.post("/api/designs/chat", json={"message": "  "}).status_code == 400
    assert c.post("/api/designs/chat", json={"message": "x", "run_id": "run-nope"}).status_code == 404
    assert c.get("/api/runs/run-nope/design").status_code == 404
    assert c.get("/api/runs/run-nope/plan.dxf").status_code == 404
    cfg = console.gateway().config
    keyless = Gateway(GatewayConfig(**{**cfg.__dict__, "api_key": ""}))
    no_key = TestClient(create_app(Console(tmp_path / "other", gateway=keyless)))
    r = no_key.post("/api/designs/chat", json={"message": "a flat"})
    assert r.status_code == 503 and "OPENAI_API_KEY" in r.json()["detail"]


def test_an_uploaded_floor_plan_is_read_checked_and_reported(env, tmp_path):
    from edp_contracts import SourceLocator
    from edp_contracts.artifacts.floor_plan import PlanBrief
    from edp_floorplan import layout, load_layout, write_dxf

    c, console, _ = env
    plan, _ = layout(
        PlanBrief.model_validate(FLAT), load_layout(), SourceLocator(file_id="x", version="v", confidence=1.0)
    )
    drawing, _ = write_dxf(plan)
    blocks = [b["name"] for b in c.get("/api/blocks").json() if b["pipeline"] == "floor_plan_read"]
    assert blocks == ["fp_read", "fp_checks", "fp_structure", "fp_space", "fp_verify", "fp_report"]
    started = c.post(
        "/api/runs", params={"pipeline": "floor_plan_read"}, files={"file": ("flat.dxf", drawing)}
    )
    run_id = started.json()["run_id"]
    view = wait(c, run_id)
    assert view["pipeline"] == "floor_plan_read" and view["status"]["state"] == "awaiting_review"
    assert view["status"]["results"][-1]["block"] == "fp_read"
    read = c.get(
        "/api/artifact", params={"uri": {a["kind"]: a["uri"] for a in view["artifacts"]}["floor_plan"]}
    )
    assert {r["name"] for r in read.json()["rooms"]} == {r.name for r in plan.rooms}
    assert c.get(f"/api/runs/{run_id}/model").json()["positions"]
    assert c.get(f"/api/runs/{run_id}/plan.dxf").content == drawing  # the uploaded drawing
    assert c.get("/api/runs").json()[0]["kind"] == "floor_plan"
    c.post(f"/api/runs/{run_id}/review", json={"decision": "approve", "reviewer": "architect"})
    view = wait(c, run_id)
    assert [r["block"] for r in view["status"]["results"]] == [
        "fp_read",
        "fp_checks",
        "fp_structure",
        "fp_space",
        "fp_verify",
        "fp_report",
    ]
    assert c.get(f"/api/runs/{run_id}/report.pdf").content[:4] == b"%PDF"
    # A read plan is not changed through the chat, and not every file is a floor plan.
    assert c.post("/api/designs/chat", json={"message": "bigger", "run_id": run_id}).status_code == 409
    png = c.post(
        "/api/runs", params={"pipeline": "floor_plan_read"}, files={"file": ("x.png", b"\x89PNG\r\n\x1a\n")}
    )
    assert png.status_code == 415
    assert (
        c.post("/api/runs", params={"pipeline": "nope"}, files={"file": ("f.dxf", drawing)}).status_code
        == 422
    )
