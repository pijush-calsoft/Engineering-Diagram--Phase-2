import io
import json

import ezdxf
import pytest

from edp_contracts import Artifact, BlockRequest, SourceLocator
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief
from edp_eval.suites.floorplan_read import run as read_suite
from edp_eval.synth.floorplans import plain_dxf, write_floorplan_set
from edp_floorplan import FloorPlanRead, layout, load_layout, write_dxf
from edp_floorplan.pack import load_json
from edp_floorplan.read import ReadError, read_dxf, room_type

SRC = SourceLocator(file_id="brief", version="v", confidence=1.0)
HOUSE = {
    "name": "house",
    "footprint_width_m": 10,
    "footprint_depth_m": 9,
    "levels": 2,
    "entrance_side": "south",
    "rooms": [
        {"name": "Living room", "type": "living", "area_m2": 32, "side": "south"},
        {"name": "Dining", "type": "dining"},
        {"name": "WC", "type": "wc"},
        {"name": "Bedroom 1", "type": "bedroom", "level": 1},
        {"name": "Bedroom 2", "type": "bedroom", "level": 1},
        {"name": "Bathroom", "type": "bathroom", "level": 1},
    ],
}


def truth() -> FloorPlan:
    return layout(PlanBrief.model_validate(HOUSE), load_layout(), SRC)[0]


def read(data: bytes):  # noqa: ANN201
    return read_dxf(data, "drawing-sha", "commit-1", load_json("residential", "reading.json"), load_layout())


def compare(t: FloorPlan, got: FloorPlan) -> None:
    assert got.footprint == pytest.approx(t.footprint, abs=1.0)
    assert len(got.levels) == len(t.levels)
    want = {(r.level, r.name): r for r in t.rooms}
    have = {(r.level, r.name): r for r in got.rooms}
    assert set(have) == set(want)
    for k, r in want.items():
        assert have[k].area_m2 == pytest.approx(r.area_m2, abs=0.1), k
        assert have[k].type == r.type, k
    kinds = lambda p: sorted(o.kind for o in p.openings)  # noqa: E731
    assert kinds(got) == kinds(t)


@pytest.mark.parametrize(
    "style",
    ["own", "lines_metres", "blocks_no_units"],
)
def test_reads_back_the_plan_in_every_drawing_style(style):
    t = truth()
    if style == "own":
        data, _ = write_dxf(t)
    elif style == "lines_metres":
        data = plain_dxf(t, metres=True, door_blocks=False, state_units=True)
    else:
        data = plain_dxf(t, metres=False, door_blocks=True, state_units=False)
    res = read(data)
    compare(t, res.plan)
    codes = {f.code for f in res.flags}
    assert "HEIGHTS_ASSUMED" in codes
    assert ("UNITS_INFERRED" in codes) == (style == "blocks_no_units")


def test_every_element_points_back_into_the_drawing():
    data, handles = write_dxf(truth())
    plan = read(data).plan
    doc = ezdxf.read(io.StringIO(data.decode()))
    present = {e.dxf.handle for e in doc.modelspace()}
    for el in [*plan.walls, *plan.openings, *plan.rooms]:
        src = el.sources[0]
        assert src.file_id == "drawing-sha" and src.version == "commit-1"
        assert src.handle and set(src.handle.split(",")) <= present, el.id
    # Heights are not on a plan: they cite the pack, with low confidence.
    assert plan.levels[0].sources[1].confidence == 0.5


def test_doors_join_the_right_rooms_and_the_entrance_opens_outside():
    plan = read(write_dxf(truth())[0]).plan
    names = {r.id: r.name for r in plan.rooms}
    doors = {tuple(sorted(names[c] for c in o.connects)) for o in plan.openings if o.kind == "door"}
    assert ("Bedroom 1", "Hall") in doors and ("Dining", "Hall") in doors
    entrance = [o for o in plan.openings if o.kind == "entrance"]
    assert len(entrance) == 1 and [names[c] for c in entrance[0].connects] == ["Living room"]
    assert sum(1 for w in plan.walls if w.exterior) >= 8


def test_a_drawing_without_walls_is_refused_with_its_layers():
    doc = ezdxf.new()
    doc.modelspace().add_line((0, 0), (1000, 0), dxfattribs={"layer": "OUTLINE"})
    out = io.StringIO()
    doc.write(out)
    with pytest.raises(ReadError, match="OUTLINE"):
        read(out.getvalue().encode())
    with pytest.raises(ReadError):
        read(b"not a drawing")


def test_room_types_from_names():
    reading = load_json("residential", "reading.json")
    assert room_type("Master bedroom", reading) == "bedroom"
    assert room_type("En-suite", reading) == "bathroom"
    assert room_type("Lounge", reading) == "living"
    assert room_type("Plant room", reading) == "other"


def test_a_name_with_no_enclosed_room_is_flagged():
    t = truth()
    data = plain_dxf(t, metres=False, door_blocks=False, state_units=True)
    doc = ezdxf.read(io.StringIO(data.decode()))
    outside = {"layer": "ROOMS", "insert": (-450, 2000)}  # just outside the wall
    doc.modelspace().add_text("Terrace", height=200, dxfattribs=outside)
    out = io.StringIO()
    doc.write(out)
    res = read(out.getvalue().encode())
    assert any(f.code == "LABEL_NOT_IN_ROOM" and "Terrace" in f.message for f in res.flags)


def test_synthetic_set_reads_completely(tmp_path):
    write_floorplan_set(tmp_path, 6, seed=11, uri_prefix="s3://test")
    summary = read_suite(tmp_path)["summary"]["all"]
    assert summary["read"] == 6 and summary["footprint_ok"] == 6
    assert summary["room_recall"] == 1.0 and summary["door_recall"] == 1.0 and summary["window_recall"] == 1.0
    assert summary["area_error_max_m2"] <= 0.1


class MemoryStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, uri: str) -> bytes:
        return self.files[uri]

    def write(self, run_id: str, block: str, name: str, data: bytes) -> str:
        uri = f"mem://{run_id}/{block}.{name}"
        self.files[uri] = data
        return uri


def test_read_block_writes_the_plan_and_stops_for_review():
    store = MemoryStore()
    store.files["mem://up/plan.dxf"] = write_dxf(truth())[0]
    loc = SourceLocator(file_id="sha-of-upload", version="c1", confidence=1.0)
    art = Artifact(kind="dxf", uri="mem://up/plan.dxf", schema_version="file", sources=[loc])
    res = FloorPlanRead(store).run(BlockRequest(run_id="r1", inputs=[art]))
    assert res.status == "needs_review"  # heights are assumed
    kinds = {a.kind: a for a in res.outputs}
    assert set(kinds) == {"floor_plan", "plan_model"}
    plan = FloorPlan.model_validate_json(store.files[kinds["floor_plan"].uri])
    assert plan.drawing_handles and all(plan.drawing_handles[r.id] for r in plan.rooms)
    assert res.metrics["read"]["rooms"] == len(plan.rooms)
    bad = Artifact(kind="dxf", uri="mem://up/bad.dxf", schema_version="file", sources=[loc])
    store.files["mem://up/bad.dxf"] = b"garbage"
    failed = FloorPlanRead(store).run(BlockRequest(run_id="r2", inputs=[bad]))
    assert failed.status == "failed" and failed.flags[0].code == "PLAN_NOT_READ"
    assert json.loads(store.files[kinds["plan_model"].uri])["positions"]
