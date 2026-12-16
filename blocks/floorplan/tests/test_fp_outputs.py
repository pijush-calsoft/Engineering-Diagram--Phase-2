import io
import json
from collections import Counter

import ezdxf

from edp_contracts import Artifact, BlockRequest, SourceLocator
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief
from edp_floorplan import FloorPlanDesign, layout, load_layout, plan_mesh, quantities, write_dxf

SRC = SourceLocator(file_id="brief-sha", version="c1", handle="brief", confidence=1.0)
BRIEF = {
    "name": "house",
    "footprint_width_m": 10,
    "footprint_depth_m": 9,
    "levels": 2,
    "entrance_side": "south",
    "rooms": [
        {"name": "Living", "type": "living", "area_m2": 24},
        {"name": "Kitchen", "type": "kitchen"},
        {"name": "WC", "type": "wc"},
        {"name": "Bed 1", "type": "bedroom", "level": 1},
        {"name": "Bed 2", "type": "bedroom", "level": 1},
        {"name": "Bath", "type": "bathroom", "level": 1},
    ],
}


class MemoryStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, uri: str) -> bytes:
        return self.files[uri]

    def write(self, run_id: str, block: str, name: str, data: bytes) -> str:
        uri = f"mem://{run_id}/{block}.{name}"
        self.files[uri] = data
        return uri


def plan() -> FloorPlan:
    return layout(PlanBrief.model_validate(BRIEF), load_layout(), SRC)[0]


def test_dxf_has_the_layers_handles_and_units():
    p = plan()
    data, handles = write_dxf(p)
    doc = ezdxf.read(io.StringIO(data.decode()))
    assert doc.header["$INSUNITS"] == 4
    layers = Counter(e.dxf.layer for e in doc.modelspace())
    assert {"A-WALL", "A-DOOR", "A-GLAZ", "A-AREA-IDEN", "A-ANNO-DIMS", "A-ANNO-TTLB"} <= set(layers)
    present = {e.dxf.handle for e in doc.modelspace()}
    for element in [*p.walls, *p.openings, *p.rooms]:
        assert handles[element.id] and set(handles[element.id]) <= present, element.id
    texts = " ".join(e.text for e in doc.modelspace().query("MTEXT"))
    assert "Living" in texts and "Bed 2" in texts
    assert len(doc.modelspace().query("DIMENSION")) >= 4


def test_mesh_is_closed_boxes_in_millimetres_with_z_up():
    p = plan()
    m = plan_mesh(p)
    n = len(m.positions) // 3
    assert m.indices and max(m.indices) < n and len(m.indices) % 3 == 0
    # Ground slab below z = 0; the top is level 1's walls (the roof is left off the view).
    assert m.bbox == (0.0, 0.0, -200.0, 10000.0, 9000.0, 5800.0)


def test_quantities_add_up():
    q = quantities(plan())
    assert q["footprint_m"] == [10.0, 9.0]
    assert q["total_gross_area_m2"] == 180.0
    lv0 = q["levels"][0]
    assert lv0["net_area_m2"] == round(sum(r["area_m2"] for r in lv0["rooms"]), 2)
    assert lv0["doors"] >= 5 and lv0["windows"] >= 3


def test_block_writes_plan_drawing_and_model_and_stops_for_assumptions():
    store = MemoryStore()
    brief = dict(BRIEF, assumptions=["footprint 10 x 9 m chosen to fit the rooms"])
    store.files["mem://in/brief.json"] = json.dumps(brief).encode()
    art = Artifact(kind="floor_plan_brief", uri="mem://in/brief.json", schema_version="0.1.0", sources=[SRC])
    result = FloorPlanDesign(store).run(BlockRequest(run_id="r1", inputs=[art]))
    assert result.status == "needs_review"
    kinds = {a.kind: a for a in result.outputs}
    assert set(kinds) == {
        "floor_plan",
        "dxf",
        "plan_model",
        "building_graph",
        "building_flows",
        "build_sequence",
        "design_intent",
        "domain_knowledge",
    }
    stored = FloorPlan.model_validate_json(store.files[kinds["floor_plan"].uri])
    assert stored.brief_uri == "mem://in/brief.json" and stored.drawing_handles
    codes = {f.code for f in result.flags}
    assert {"DESIGN_ASSUMPTION", "ILLUSTRATIVE_SETTINGS"} <= codes
    assumption = next(f for f in result.flags if f.code == "DESIGN_ASSUMPTION")
    assert assumption.target and assumption.target.handle == "assumptions[0]"
    assert result.metrics["quantities"]["total_gross_area_m2"] == 180.0
    assert result.metrics["pack"]["illustrative"] is True


def test_block_without_assumptions_or_layout_notes_completes():
    store = MemoryStore()
    brief = {
        "name": "flat",
        "footprint_width_m": 12,
        "footprint_depth_m": 9,
        "rooms": [
            {"name": "Living", "type": "living", "area_m2": 30},
            {"name": "Kitchen", "type": "kitchen", "area_m2": 25},
            {"name": "Bedroom", "type": "bedroom", "area_m2": 20},
            {"name": "Bath", "type": "bathroom", "area_m2": 10},
        ],
    }
    store.files["mem://in/b.json"] = json.dumps(brief).encode()
    art = Artifact(kind="floor_plan_brief", uri="mem://in/b.json", schema_version="0.1.0", sources=[SRC])
    result = FloorPlanDesign(store).run(BlockRequest(run_id="r2", inputs=[art]))
    assert result.status == "ok", [f.message for f in result.flags]


def test_block_fails_on_an_impossible_brief_with_reasons():
    store = MemoryStore()
    rooms = [{"name": "R", "type": "other"}] * 4
    bad = {"name": "x", "footprint_width_m": 3, "footprint_depth_m": 3, "rooms": rooms}
    store.files["mem://in/bad.json"] = json.dumps(bad).encode()
    art = Artifact(kind="floor_plan_brief", uri="mem://in/bad.json", schema_version="0.1.0", sources=[SRC])
    result = FloorPlanDesign(store).run(BlockRequest(run_id="r3", inputs=[art]))
    assert result.status == "failed" and result.flags[0].code == "LAYOUT_IMPOSSIBLE"
