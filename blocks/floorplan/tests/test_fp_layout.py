import pytest

from edp_contracts import SourceLocator
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief
from edp_floorplan import LayoutError, layout, load_layout
from edp_floorplan.geometry import axis

SRC = SourceLocator(file_id="brief-sha", version="c1", confidence=1.0)


def brief(**kw) -> PlanBrief:
    base = {
        "name": "2-bed flat",
        "footprint_width_m": 12,
        "footprint_depth_m": 9,
        "rooms": [
            {"name": "Living", "type": "living", "area_m2": 22, "side": "south"},
            {"name": "Kitchen", "type": "kitchen", "area_m2": 10, "side": "north"},
            {"name": "Bedroom 1", "type": "bedroom", "area_m2": 13},
            {"name": "Bedroom 2", "type": "bedroom", "area_m2": 10},
            {"name": "Bathroom", "type": "bathroom", "area_m2": 5},
        ],
    }
    base.update(kw)
    return PlanBrief.model_validate(base)


def plan_of(b: PlanBrief) -> tuple[FloorPlan, list]:
    return layout(b, load_layout(), SRC)


def bbox(poly):
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def overlap(a, b) -> bool:
    ax0, ay0, ax1, ay1 = bbox(a)
    bx0, by0, bx1, by1 = bbox(b)
    return min(ax1, bx1) - max(ax0, bx0) > 1 and min(ay1, by1) - max(ay0, by0) > 1


def test_two_row_flat_rooms_fit_inside_and_do_not_overlap():
    plan, _ = plan_of(brief())
    pack = load_layout()
    te = pack["exterior_wall_thickness"]
    W, D = plan.footprint
    assert (W, D) == (12000.0, 9000.0)
    rooms = plan.rooms
    assert {r.name for r in rooms} == {"Living", "Kitchen", "Bedroom 1", "Bedroom 2", "Bathroom", "Hall"}
    for r in rooms:
        x0, y0, x1, y1 = bbox(r.polygon)
        assert te - 1 <= x0 < x1 <= W - te + 1 and te - 1 <= y0 < y1 <= D - te + 1
        assert r.area_m2 == pytest.approx((x1 - x0) * (y1 - y0) / 1e6, abs=0.01)
        assert r.sources  # plan principle 1
    for i, a in enumerate(rooms):
        for b in rooms[i + 1 :]:
            assert not overlap(a.polygon, b.polygon), (a.name, b.name)
    # The net areas plus the wall areas make up the footprint.
    walls = sum(axis(w).length * w.thickness for w in plan.walls if not w.exterior) / 1e6
    assert sum(r.area_m2 for r in rooms) + walls < W * D / 1e6


def test_sides_asked_for_are_honoured():
    plan, _ = plan_of(brief())
    by = {r.name: bbox(r.polygon) for r in plan.rooms}
    te = load_layout()["exterior_wall_thickness"]
    assert by["Living"][1] == pytest.approx(te)  # on the south wall
    assert by["Kitchen"][3] == pytest.approx(9000 - te)  # on the north wall


def test_every_room_has_a_door_to_the_hall_and_the_hall_an_entrance():
    plan, _ = plan_of(brief())
    hall = next(r for r in plan.rooms if r.type == "hall")
    doors = [o for o in plan.openings if o.kind == "door"]
    for r in plan.rooms:
        if r is hall:
            continue
        assert any(set(o.connects) == {r.id, hall.id} for o in doors), r.name
    entrance = [o for o in plan.openings if o.kind == "entrance"]
    assert len(entrance) == 1 and entrance[0].connects == [hall.id]


def test_habitable_rooms_get_windows_on_outside_walls_and_openings_fit_their_walls():
    plan, _ = plan_of(brief())
    walls = {w.id: w for w in plan.walls}
    lit = {c for o in plan.openings if o.kind == "window" for c in o.connects}
    for r in plan.rooms:
        if r.type in ("living", "kitchen", "bedroom", "bathroom"):
            assert r.id in lit, r.name
    for o in plan.openings:
        w = walls[o.wall]
        length = axis(w).length
        assert 0 <= o.offset - o.width / 2 and o.offset + o.width / 2 <= length + w.thickness, o.id
        if o.kind == "window":
            assert w.exterior


def test_openings_on_one_wall_do_not_overlap():
    plan, _ = plan_of(brief(entrance_side="south"))
    by_wall: dict[str, list] = {}
    for o in plan.openings:
        by_wall.setdefault(o.wall, []).append(o)
    for ops in by_wall.values():
        ops.sort(key=lambda o: o.offset)
        for a, b in zip(ops, ops[1:], strict=False):
            assert a.offset + a.width / 2 <= b.offset - b.width / 2 + 0.1


def test_fixed_width_is_kept():
    b = brief()
    b.rooms[2].width_m = 4.0
    plan, _ = plan_of(b)
    bed = next(r for r in plan.rooms if r.name == "Bedroom 1")
    x0, _, x1, _ = bbox(bed.polygon)
    assert x1 - x0 == pytest.approx(4000.0)


def test_two_storeys_get_a_stair_in_the_same_place():
    b = brief(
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
    plan, flags = plan_of(b)
    stairs = [bbox(r.polygon) for r in plan.rooms if r.type == "stair"]
    assert len(stairs) == 2 and stairs[0] == stairs[1]
    assert [lv.elevation for lv in plan.levels] == [0.0, 3000.0]
    assert "STAIR_ADDED" in {f.code for f in flags} and "STAIR_OPENING_NOT_MODELLED" not in {
        f.code for f in flags
    }
    # The floor over the flight is cut away over the stair room (stage D8); the roof is not.
    lower_stair = next(r for r in plan.rooms if r.type == "stair" and r.level == 0)
    by_level = {s.level: s for s in plan.slabs}
    assert by_level[1].holes == [lower_stair.polygon] and by_level[0].holes == [] and by_level[2].holes == []
    assert sum(1 for o in plan.openings if o.kind == "entrance") == 1
    # The narrow WC still gets room for its door.
    wc = bbox(next(r for r in plan.rooms if r.name == "WC").polygon)
    pack = load_layout()
    assert wc[2] - wc[0] >= pack["door_width"] + 2 * pack["opening_end_clearance"] - 0.1


def test_small_plan_is_one_row_with_rooms_joined_door_to_door():
    b = brief(
        name="studio",
        footprint_width_m=7,
        footprint_depth_m=6,
        rooms=[{"name": "Studio", "type": "living"}, {"name": "Shower", "type": "bathroom", "width_m": 1.8}],
    )
    plan, _ = plan_of(b)
    assert not any(r.type == "hall" for r in plan.rooms)
    studio, shower = (next(r for r in plan.rooms if r.name == n) for n in ("Studio", "Shower"))
    assert any(set(o.connects) == {studio.id, shower.id} for o in plan.openings if o.kind == "door")
    assert [o.connects for o in plan.openings if o.kind == "entrance"] == [[studio.id]]


def test_impossible_briefs_raise_reasons():
    beds = [{"name": f"B{i}", "type": "bedroom"} for i in range(6)]
    with pytest.raises(LayoutError) as e:
        plan_of(brief(footprint_width_m=5, footprint_depth_m=5, rooms=beds))
    assert "deep" in e.value.reasons[0]
    south = [{"name": f"B{i}", "type": "bedroom", "side": "south"} for i in range(4)]
    with pytest.raises(LayoutError) as e:
        plan_of(brief(footprint_width_m=4, rooms=[*south, {"name": "K", "type": "kitchen"}]))
    assert "wide" in e.value.reasons[0]
    with pytest.raises(LayoutError):
        plan_of(brief(rooms=[{"name": "Attic", "type": "other", "level": 2}]))


def test_target_area_shortfall_is_flagged():
    b = brief(footprint_width_m=8, footprint_depth_m=7.5)
    _, flags = plan_of(b)
    short = [f for f in flags if f.code == "TARGET_AREA_NOT_MET"]
    assert short and all(f.target and (f.target.handle or "").startswith("rooms[") for f in short)


def test_layout_is_deterministic():
    a, _ = plan_of(brief())
    b, _ = plan_of(brief())
    assert a.model_dump() == b.model_dump()
