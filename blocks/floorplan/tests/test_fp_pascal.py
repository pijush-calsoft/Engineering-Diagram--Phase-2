"""Pascal Editor's own checks on our plans (stage D8, OD-91), run by the adapter in pascal/ on their
vendored code."""

import pytest
from test_fp_layout import brief, plan_of

from edp_floorplan import pascal
from edp_floorplan.components import building_graph
from edp_floorplan.flows import building_flows
from edp_floorplan.pack import load_json, load_layout

pytestmark = pytest.mark.skipif(not pascal.available(), reason="needs Node.js and a build of pascal/")

HOUSE = dict(
    name="house",
    footprint_width_m=10,
    levels=2,
    rooms=[
        {"name": "Living", "type": "living", "area_m2": 24},
        {"name": "Kitchen", "type": "kitchen"},
        {"name": "WC", "type": "wc"},
        {"name": "Bed 1", "type": "bedroom", "level": 1},
        {"name": "Bed 2", "type": "bedroom", "level": 1},
        {"name": "Bath", "type": "bathroom", "level": 1},
    ],
)


def scene_of(**kw):
    plan, _ = plan_of(brief(**kw))
    fl = building_flows(
        plan,
        building_graph(plan),
        load_json("residential", "structure.json"),
        load_json("residential", "flows.json"),
    )
    p = load_layout()
    nodes = pascal.scene(
        plan,
        load_json("residential", "knowledge.json").data["room_types"],
        fl,
        stair_width_mm=p["stair_clear_width"],
        stair_landing_mm=p["stair_landing_depth"],
        stair_flights=int(p["stair_flights"]),
    )
    return plan, nodes


def test_pascal_finds_nothing_wrong_with_a_two_storey_house():
    plan, nodes = scene_of(**HOUSE)
    a = pascal.shared().call("analyse", nodes=nodes)
    assert a["errors"] == []
    # Pascal's U preset fits the stair room the layout set aside: 17 risers in two flights on a half landing.
    [shaped] = a["shaped"]
    assert shaped["layout"] == "u" and [f["risers"] for f in shaped["flights"]] == [9, 8]
    # Within Pascal's riser, going, comfort and headroom targets; its opening stays inside the stair room.
    [stair] = a["stairs"]
    assert stair["diagnostics"] == [] and stair["headroom"]["minimum"] >= 2.0
    [opening] = a["openings"]
    assert opening["outside_planned"] < 1e-6 and opening["area"] > 0
    # Pascal's own self-check finds no problem, and its walking graph reaches every room from outside.
    assert a["verify"]["issues"] == []
    rooms = {n["edp"].get("id") for n in a["circulation"]["nodes"] if n["kind"] == "room" and n["reached"]}
    assert rooms == {r.id for r in plan.rooms}
    assert a["circulation"]["issues"] == []


def test_a_bathroom_over_the_living_room_is_seen():
    _, nodes = scene_of(**HOUSE)
    stacks = pascal.shared().call("analyse", nodes=nodes)["stacks"]
    assert any(s["upper_edp"]["wet"] and s["lower_edp"]["habitable"] for s in stacks)


def test_fp_space_writes_the_spatial_model_and_both_sides_agree():
    from test_fp_outputs import MemoryStore

    from edp_contracts import Artifact, BlockRequest
    from edp_contracts.artifacts.spatial_model import SpatialModel
    from edp_floorplan import FloorPlanSpace

    plan, _ = plan_of(brief(**HOUSE))
    fl = building_flows(
        plan,
        building_graph(plan),
        load_json("residential", "structure.json"),
        load_json("residential", "flows.json"),
    )
    store = MemoryStore()
    store.files["mem://in/floor_plan.json"] = plan.model_dump_json().encode()
    store.files["mem://in/building_flows.json"] = fl.model_dump_json().encode()
    inputs = [
        Artifact(kind="floor_plan", uri="mem://in/floor_plan.json", schema_version="0.3.0", sources=[]),
        Artifact(
            kind="building_flows", uri="mem://in/building_flows.json", schema_version="0.1.0", sources=[]
        ),
    ]
    result = FloorPlanSpace(store).run(BlockRequest(run_id="r1", inputs=inputs))
    m = SpatialModel.model_validate_json(store.files[result.outputs[0].uri])
    assert m.engine and m.engine.startswith("pascal-core")
    # What both measure agrees: clear heights, rooms over rooms, the rooms walked to.
    assert {g.id: g.agree for g in m.agreements} == dict.fromkeys(
        ["space.clear_height", "space.stacks", "space.reach"], True
    )
    assert all(w.pascal and w.ours for w in m.walks)
    [stair] = m.stairs
    assert stair.layout == "u" and stair.flights == [9, 8] and stair.diagnostics == []
    assert 600 <= stair.comfort_mm <= 650 and stair.headroom_mm and stair.headroom_mm >= 2000
    # Our stacking rule finds the bathroom over the living room; Pascal's self-check finds nothing.
    codes = {f.code for f in m.findings}
    assert "WET_OVER_HABITABLE" in codes and not {f.code for f in m.findings if f.source == "pascal"}
    assert result.status == "needs_review"
    # The scene goes with the model for the console's viewer.
    assert {n["type"] for n in m.scene} >= {
        "site",
        "building",
        "level",
        "wall",
        "slab",
        "zone",
        "stair",
        "ceiling",
    }
