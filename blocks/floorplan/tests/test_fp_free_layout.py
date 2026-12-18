"""Stage D10 (OD-93): freer layouts. A corner of the footprint left out (an L-shaped plan, its rooms there
shallower or L-shaped), a room entered through another (an en-suite through its bedroom), and doors near an
end of their wall, placed where their swings keep clear (Pascal Editor's door keep-out, in ``plangeom``)."""

import pytest
from test_fp_layout import SRC, brief, plan_of

from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief
from edp_floorplan import LayoutError, layout, load_layout, pascal
from edp_floorplan.components import building_graph
from edp_floorplan.drawing import write_dxf
from edp_floorplan.flows import building_flows
from edp_floorplan.pack import load_json
from edp_floorplan.plangeom import (
    clear_dims,
    corner_cuts,
    largest_rectangle,
    overlap_area,
    point_in_polygon,
    polygon_area,
    polygon_contains_polygon,
    rect_less,
    rectangles,
)
from edp_floorplan.proposals import apply_edit, assess, describe, dispose, plan_brief, proposal
from edp_floorplan.read import read_dxf
from edp_floorplan.rules import check_rules
from edp_floorplan.verify import analyse, verify

RULES = load_json("residential", "rules.json")
CORNERS = ["north-east", "north-west", "south-east", "south-west"]


def l_house(corner: str = "north-west", levels: int = 2, **kw) -> PlanBrief:
    rooms = [
        {"name": "Living", "type": "living", "area_m2": 22},
        {"name": "Kitchen", "type": "kitchen", "area_m2": 10},
        {"name": "Bedroom 1", "type": "bedroom", "area_m2": 14},
        {"name": "En-suite", "type": "bathroom", "area_m2": 7, "through": "Bedroom 1"},
        {"name": "Bedroom 2", "type": "bedroom", "area_m2": 11},
        {"name": "WC", "type": "wc", "area_m2": 2},
    ]
    if levels > 1:
        rooms += [
            {"name": "Bedroom 3", "type": "bedroom", "level": 1, "area_m2": 12},
            {"name": "Bath", "type": "bathroom", "level": 1, "area_m2": 5},
            {"name": "Bedroom 4", "type": "bedroom", "level": 1, "area_m2": 12},
            {"name": "Study", "type": "study", "level": 1, "area_m2": 8},
        ]
    return brief(
        name="L house",
        footprint_width_m=14,
        footprint_depth_m=10,
        levels=levels,
        footprint_cuts=[{"corner": corner, "width_m": 4, "depth_m": 2}],
        rooms=rooms,
        **kw,
    )


def by_name(plan: FloorPlan, name: str, level: int = 0):
    return next(r for r in plan.rooms if r.name == name and r.level == level)


def failed(plan: FloorPlan) -> list[str]:
    return [r.message for r in check_rules(plan, RULES, "mem://plan").results if not r.passed]


# --- geometry ported from Pascal and the outlines ---------------------------------------------------------


def test_plan_geometry_measures_an_l_shape():
    ell = rect_less((0, 0, 10, 6), [(6, 3, 10, 6)])
    assert polygon_area(ell) == 48
    assert rectangles(ell) == [(0, 0, 10, 3), (0, 3, 6, 6)]
    assert largest_rectangle(ell) == (0, 0, 6, 6) and clear_dims(ell) == (6, 6)
    tall = rect_less((0, 0, 10, 6), [(3, 2, 10, 6)])  # a long shallow strip and a narrow tall arm
    assert largest_rectangle(tall) == (0, 0, 10, 2) and clear_dims(tall) == (3, 6)
    assert point_in_polygon((8, 4), ell) is False and point_in_polygon((2, 4), ell) is True
    assert overlap_area(ell, [(0, 0), (10, 0), (10, 6), (0, 6)]) == 48
    assert corner_cuts((10, 6), ell) == [("north-east", 4, 3)]
    assert corner_cuts((10, 6), []) == []


# --- a corner left out ------------------------------------------------------------------------------------


@pytest.mark.parametrize("corner", CORNERS)
def test_every_corner_can_be_left_out(corner):
    plan, _ = plan_of(l_house(corner, levels=1))
    W, D = plan.footprint
    assert polygon_area(plan.outline) == pytest.approx(W * D - 4000 * 2000)
    assert corner_cuts(plan.footprint, plan.outline) == [(corner, 4000, 2000)]
    te = load_layout()["exterior_wall_thickness"]
    rooms = plan.rooms
    for r in rooms:
        assert polygon_contains_polygon(plan.outline, r.polygon), r.name
        assert r.area_m2 == pytest.approx(polygon_area(r.polygon) / 1e6, abs=0.01)
    for i, a in enumerate(rooms):
        for b in rooms[i + 1 :]:
            assert overlap_area(a.polygon, b.polygon) < 1, (a.name, b.name)
    # The outside walls run all round the outline, a half wall in: the outline's perimeter less four walls.
    perimeter = sum(
        abs(p[0] - q[0]) + abs(p[1] - q[1])
        for p, q in zip(plan.outline, plan.outline[1:] + plan.outline[:1], strict=True)
    )
    outside = sum(abs(w.end[0] - w.start[0]) + abs(w.end[1] - w.start[1]) for w in plan.walls if w.exterior)
    assert outside == pytest.approx(perimeter - 4 * te, abs=1)
    for s in plan.slabs:
        assert s.polygon == plan.outline
    assert failed(plan) == []


def test_the_stair_keeps_to_the_end_of_its_row_away_from_a_corner_left_out():
    plan, _ = plan_of(l_house("north-west"))
    stair = by_name(plan, "Stair")
    assert len(stair.polygon) == 4
    assert min(p[0] for p in stair.polygon) > plan.footprint[0] / 2  # east, away from the north-west corner
    assert failed(plan) == []


def test_a_room_the_corner_cuts_into_is_l_shaped_and_as_wide_as_its_wider_part():
    plan, _ = plan_of(l_house("north-west"))
    bed = next(r for r in plan.rooms if r.type == "bedroom" and len(r.polygon) == 6)
    width = next(
        r
        for r in check_rules(plan, RULES, "mem://plan").results
        if r.rule == "min_width_m.bedroom" and r.element == bed.id
    )
    assert width.value == pytest.approx(clear_dims(bed.polygon)[0] / 1000, abs=0.001)


def test_a_corner_too_deep_for_the_rooms_there_is_refused_with_how_deep_it_may_be():
    b = l_house("north-east", levels=1)
    b.footprint_cuts[0].depth_m = 5
    with pytest.raises(LayoutError) as e:
        layout(b, load_layout(), SRC)
    [reason] = e.value.reasons
    assert reason.startswith("the north-east corner left out is 5 m")
    most = float(reason.split("at most ")[1].split(" m")[0])
    b.footprint_cuts[0].depth_m = most
    assert plan_of(b)[0].outline  # the depth it gives is laid out
    twice = brief(
        footprint_cuts=[
            {"corner": "north-east", "width_m": 2, "depth_m": 2},
            {"corner": "north-east", "width_m": 3, "depth_m": 2},
        ]
    )
    with pytest.raises(LayoutError, match="left out twice"):
        plan_of(twice)


def test_an_l_shaped_plan_reads_back_from_its_drawing():
    plan, _ = plan_of(l_house("north-west"))
    data, _ = write_dxf(plan)
    got = read_dxf(data, "f", "v", load_json("residential", "reading.json"), load_layout()).plan
    assert got.outline == plan.outline
    assert [s.polygon for s in got.slabs] == [plan.outline] * len(got.slabs)
    for r in plan.rooms:
        q = by_name(got, r.name, r.level)
        assert len(q.polygon) == len(r.polygon), r.name
        assert q.area_m2 == pytest.approx(r.area_m2, abs=0.1), r.name


def test_the_whole_design_is_checked_and_verified_on_an_l_shaped_house():
    b = l_house("north-west")
    plan, _ = plan_of(b)
    run = analyse(plan, brief=b, brief_source=SRC)
    v = verify(run, load_json("residential", "requirements.json"))
    assert [c.id for c in v.cross_checks if c.passed is False] == []
    assert [r.id for r in v.requirements if r.level == "must" and r.verdict == "not_met"] == []
    # The slab over an L-shaped room rests on the room's walls: no beam where its rectangles meet.
    bed = by_name(plan, "Bedroom 4", 1)
    assert not [m for m in run.flows.members if m.kind == "beam" and bed.name in m.reason]


def test_the_load_on_an_l_shaped_room_goes_to_its_own_walls():
    plan, _ = plan_of(l_house("north-west"))
    fl = building_flows(
        plan,
        building_graph(plan),
        load_json("residential", "structure.json"),
        load_json("residential", "flows.json"),
    )
    bed = by_name(plan, "Bedroom 4", 1)
    panel = next(p for p in fl.panels if p.room == bed.id)
    assert panel.area_m2 == pytest.approx(bed.area_m2, abs=0.01)


# --- rooms entered through rooms ----------------------------------------------------------------------------


def test_an_en_suite_is_entered_through_its_bedroom():
    plan, _ = plan_of(l_house("north-east", levels=1))
    ens, bed = by_name(plan, "En-suite"), by_name(plan, "Bedroom 1")
    doors = [o for o in plan.openings if o.kind == "door" and ens.id in o.connects]
    assert [d.connects for d in doors] == [[ens.id, bed.id]]
    results = check_rules(plan, RULES, "mem://plan").results
    through = [r for r in results if r.rule == "access.through_room"]
    assert [(r.element, r.passed) for r in through] == [(ens.id, True)]
    assert all(r.passed for r in results if r.rule == "access.reachable")
    # A WC through the kitchen does not suit it.
    plan2, _ = plan_of(
        brief(
            rooms=[
                *brief().model_dump()["rooms"],
                {"name": "WC", "type": "wc", "area_m2": 2, "through": "Kitchen"},
            ]
        )
    )
    bad = [r for r in check_rules(plan2, RULES, "mem://plan").results if r.rule == "access.through_room"]
    assert [r.passed for r in bad] == [False]
    assert "a wc may be entered through bedroom, living, utility" in bad[0].message


def test_a_room_entered_through_a_room_not_there_is_refused():
    with pytest.raises(LayoutError, match="not on level 0"):
        plan_of(
            brief(
                rooms=[*brief().model_dump()["rooms"], {"name": "Ens", "type": "bathroom", "through": "Den"}]
            )
        )


# --- doors --------------------------------------------------------------------------------------------------


def test_doors_are_placed_where_their_swings_keep_clear():
    plan, _ = plan_of(l_house("north-east"))
    walls = {w.id: w for w in plan.walls}
    results = check_rules(plan, RULES, "mem://plan").results
    zones = [r for r in results if r.rule == "door_clear_zone"]
    assert zones and all(r.passed for r in zones)
    # A bedroom's door is near an end of its wall (the pack's door_at_end_types); a kitchen's in the middle.
    for name, middle in (("Bedroom 2", False), ("Kitchen", True)):
        room = by_name(plan, name)
        door = next(o for o in plan.openings if o.kind == "door" and o.connects[0] == room.id)
        w = walls[door.wall]
        xs = sorted(p[0] for p in room.polygon)
        centre = w.start[0] + door.offset
        assert (abs(centre - (xs[0] + xs[-1]) / 2) < 1) is middle, name
    # Two doors in the same place swing into each other.
    door = next(o for o in plan.openings if o.kind == "door")
    twin = door.model_copy(update={"id": door.id + "x"})
    clash = plan.model_copy(update={"openings": [*plan.openings, twin]})
    bad = [
        r
        for r in check_rules(clash, RULES, "mem://plan").results
        if r.rule == "door_clear_zone" and not r.passed
    ]
    assert {r.element for r in bad} == {door.id, twin.id}


def test_a_door_asked_for_in_the_middle_is_in_the_middle():
    rooms = brief().model_dump()["rooms"]
    rooms[2]["door_at"] = "middle"
    plan, _ = plan_of(brief(rooms=rooms))
    room = by_name(plan, rooms[2]["name"])
    door = next(o for o in plan.openings if o.kind == "door" and o.connects[0] == room.id)
    wall = next(w for w in plan.walls if w.id == door.wall)
    xs = sorted(p[0] for p in room.polygon)
    assert wall.start[0] + door.offset == pytest.approx((xs[0] + xs[-1]) / 2, abs=1)


# --- the engine (D7) -------------------------------------------------------------------------------------


def test_the_engine_reads_and_disposes_of_corners_and_rooms_entered_through_rooms():
    b = l_house("north-east", levels=1)
    assert describe("cut:north-east:=4x2") == "the north-east corner left out, 4 x 2 m"
    assert apply_edit(b, "cut:north-east:=none").footprint_cuts == []
    assert apply_edit(b, "room:En-suite@0.through:=none").rooms[3].through is None
    assert apply_edit(b, "room:Bedroom 2@0.door:=middle").rooms[4].door_at == "middle"
    plan, _ = plan_of(b)
    again = plan_brief(plan)
    assert [(c.corner, c.width_m, c.depth_m) for c in again.footprint_cuts] == [("north-east", 4, 2)]
    base = assess(b)
    d = dispose(proposal("person", ["cut:north-east:=3x2"]), base, requested=True)
    assert d.decision != "rejected", d.reasons
    assert d.changes == ["the north-east corner left out, 3 x 2 m"]


@pytest.mark.skipif(not pascal.available(), reason="needs Node.js and a build of pascal/")
def test_an_l_shaped_plan_goes_to_pascal_and_back():
    from test_fp_pascal import scene_of
    from test_fp_scene_read import graph

    from edp_floorplan.scene_read import read_scene

    kw = l_house("south-east").model_dump()
    plan, nodes = scene_of(
        **{
            k: kw[k]
            for k in ("name", "footprint_width_m", "footprint_depth_m", "levels", "rooms", "footprint_cuts")
        }
    )
    got = read_scene(graph(nodes), base=plan).plan
    assert got.outline == plan.outline
    for r in plan.rooms:
        assert by_name(got, r.name, r.level).area_m2 == pytest.approx(r.area_m2, abs=0.05), r.name
