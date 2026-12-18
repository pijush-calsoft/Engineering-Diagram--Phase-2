"""Stage D9 (OD-92): a plan edited in 3D in Pascal Editor's scene, read back into a floor plan and disposed of
by the engine of stage D7 as the person's own change; and a plan out to IFC and back by Pascal's converter."""

import base64
import copy

import pytest
from test_fp_pascal import HOUSE, scene_of

from edp_floorplan import pascal
from edp_floorplan.pack import load_json
from edp_floorplan.proposals import dispose_plan, measure, scene_changes
from edp_floorplan.scene_read import SceneError, read_scene

needs_pascal = pytest.mark.skipif(not pascal.available(), reason="needs Node.js and a build of pascal/")


@pytest.fixture(scope="module")
def house():
    plan, nodes = scene_of(**HOUSE)
    return plan, nodes, measure(plan, [])


def graph(nodes: list[dict]) -> dict:
    return {
        "nodes": {n["id"]: n for n in nodes},
        "rootNodeIds": [n["id"] for n in nodes if n.get("parentId") is None],
    }


def _inside(pt: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    x, y = pt
    c = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def redetected(nodes: list[dict]) -> list[dict]:
    """The scene as Pascal's editor holds it once its space detection has run: every zone redrawn from the
    walls (to their centrelines)."""
    found = pascal.shared().call("detect_rooms", nodes=nodes)["rooms"]
    out = copy.deepcopy(nodes)
    for n in out:
        if n["type"] != "zone":
            continue
        cx = sum(p[0] for p in n["polygon"]) / len(n["polygon"])
        cz = sum(p[1] for p in n["polygon"]) / len(n["polygon"])
        polys = [[(q["x"], q["y"]) for q in poly] for poly in found.get(n["parentId"], [])]
        hit = next(poly for poly in polys if _inside((cx, cz), poly))
        n["polygon"] = [list(p) for p in hit]
    return out


def test_the_scene_of_a_plan_reads_back_as_the_same_plan(house):
    plan, nodes, _ = house
    got = read_scene(graph(nodes), base=plan)
    q = got.plan
    assert not got.flags and not got.added and not got.removed
    assert q.footprint == plan.footprint and len(q.levels) == len(plan.levels)
    for what, f in [
        ("walls", lambda w: (w.level, w.start, w.end, w.thickness, w.height, w.exterior, sorted(w.spaces))),
        ("openings", lambda o: (o.wall, o.kind, o.offset, o.width, o.height, o.sill, sorted(o.connects))),
        ("rooms", lambda r: (r.level, r.name, r.type, r.area_m2, r.target_area_m2)),
        ("slabs", lambda s: (s.level, s.thickness, len(s.holes))),
    ]:
        assert {x.id: f(x) for x in getattr(q, what)} == {x.id: f(x) for x in getattr(plan, what)}, what
    assert scene_changes(plan, q) == []
    # The scene's nodes are cited: an edit can be traced to the node it came from.
    assert all(r.sources and r.sources[0].handle for r in q.rooms)


def test_a_scene_that_is_not_one_is_refused():
    with pytest.raises(SceneError):
        read_scene({"nodes": {}, "rootNodeIds": []})


@needs_pascal
def test_rooms_pascal_redraws_to_the_wall_centrelines_are_measured_to_the_faces(house):
    plan, nodes, _ = house
    got = read_scene(graph(redetected(nodes)), base=plan)
    assert not got.flags
    assert {r.id: r.area_m2 for r in got.plan.rooms} == {r.id: r.area_m2 for r in plan.rooms}


def test_the_engine_disposes_of_3d_edits_as_the_persons_own(house):
    plan, nodes, base = house
    same = read_scene(graph(nodes), base=plan)
    d, _ = dispose_plan(same.plan, same.flags, base)
    assert d.decision == "rejected" and d.rule == "R1 edits"
    # A door slid 300 mm along its wall: a small change that gives nothing up.
    ns = copy.deepcopy(nodes)
    door = next(n for n in ns if n["type"] == "door" and n["metadata"]["edp"]["kind"] == "door")
    door["position"][0] += 0.3
    got = read_scene(graph(ns), base=plan)
    d, assessed = dispose_plan(got.plan, got.flags, base, stated=["room:Living@0.area"])
    assert d.decision == "approved" and d.validated and d.verified and not d.costs
    assert d.proposal.source == "person" and d.proposal.edits == [
        f"scene:{door['metadata']['edp']['id']}:moved"
    ]
    assert assessed is not None and d.reach.get("opening") == 1
    # An edit that changes a value the person fixed is refused (R2): the WC drawn smaller, its area fixed.
    ns = copy.deepcopy(nodes)
    wc = next(r for r in plan.rooms if r.name == "WC")
    zone = next(n for n in ns if n["type"] == "zone" and n["metadata"]["edp"]["id"] == wc.id)
    right = max(p[0] for p in zone["polygon"])
    zone["polygon"] = [[round(p[0] - 0.2, 4) if p[0] == right else p[0], p[1]] for p in zone["polygon"]]
    got = read_scene(graph(ns), base=plan)
    d, _ = dispose_plan(got.plan, got.flags, base, locked=[f"room:WC@{wc.level}.area"])
    assert d.decision == "rejected" and d.rule == "R2 fixed"
    d, _ = dispose_plan(got.plan, got.flags, base)
    assert d.rule != "R2 fixed" and any(c.startswith("WC") for c in d.changes)


@needs_pascal
def test_a_wall_moved_so_a_room_is_too_narrow_is_referred_with_what_now_fails(house):
    plan, nodes, base = house
    names = {r.id: r.name for r in plan.rooms}
    wall = next(
        w for w in plan.walls
        if w.level == 0 and len(w.spaces) == 2 and w.start[0] == w.end[0]
        and {names[s] for s in w.spaces} == {"Kitchen", "WC"}
    )  # fmt: skip
    ns = copy.deepcopy(nodes)
    node = next(n for n in ns if n["type"] == "wall" and n["metadata"]["edp"]["id"] == wall.id)
    toward_wc = 0.5 if any(
        r.name == "WC" and min(p[0] for p in r.polygon) > wall.start[0] for r in plan.rooms
    ) else -0.5  # fmt: skip
    # As Pascal's wall-move tool does: the wall moves, and the ends of the walls joined to it move with it.
    x = node["start"][0]
    for n in ns:
        if n["type"] == "wall" and n["parentId"] == node["parentId"]:
            for end in ("start", "end"):
                if abs(n[end][0] - x) < 1e-3:
                    n[end][0] = round(n[end][0] + toward_wc, 4)
    got = read_scene(graph(redetected(ns)), base=plan)
    d, _ = dispose_plan(got.plan, got.flags, base)
    assert d.decision == "referred", (d.rule, d.reasons, [f.code for f in got.flags])
    assert any(c.startswith("WC") for c in d.changes)
    assert any(r.startswith("now fails") and "WC" in r for r in d.reasons)


def test_a_door_added_in_3d_is_listed_and_read_with_the_rooms_it_joins(house):
    plan, nodes, base = house
    ns = copy.deepcopy(nodes)
    door = next(n for n in ns if n["type"] == "door" and n["metadata"]["edp"]["kind"] == "door")
    wall = next(n for n in ns if n["id"] == door["parentId"])
    length = ((wall["end"][0] - wall["start"][0]) ** 2 + (wall["end"][1] - wall["start"][1]) ** 2) ** 0.5
    added = copy.deepcopy(door)
    added["id"] = "door_added_in_3d"
    added["metadata"] = {}
    added["position"][0] = round(length - 0.6, 3) if door["position"][0] < length / 2 else 0.6
    ns.append(added)
    got = read_scene(graph(ns), base=plan)
    new = [o for o in got.plan.openings if o.id in got.added]
    assert len(new) == 1 and new[0].kind == "door" and len(new[0].connects) == 2
    assert f"scene:{new[0].id}:added" in [edit for edit, _, _ in scene_changes(plan, got.plan)]


def test_room_types_come_from_names_when_the_scene_does_not_carry_them(house):
    plan, nodes, _ = house
    ns = copy.deepcopy(nodes)
    for n in ns:
        if n["type"] == "zone":
            n["metadata"] = {}
            n.pop("occupancy", None)
    got = read_scene(graph(ns), reading=load_json("residential", "reading.json"))
    assert sorted((r.name, r.type) for r in got.plan.rooms) == sorted((r.name, r.type) for r in plan.rooms)


@needs_pascal
def test_a_plan_goes_out_as_ifc_and_comes_back_by_pascals_converter(house):
    plan, nodes, _ = house
    px = pascal.shared()
    scene = px.call("analyse", nodes=nodes)["scene"]
    out = px.call("ifc_export", nodes=scene, name=plan.name, timestamp="2026-12-17T00:00:00Z")
    assert not out["errors"] and out["ifc"].startswith("ISO-10303-21;")
    again = px.call("ifc_export", nodes=scene, name=plan.name, timestamp="2026-12-17T00:00:00Z")
    assert again["ifc"] == out["ifc"]  # the same scene, the same file
    back = px.call("ifc_import", data_b64=base64.b64encode(out["ifc"].encode()).decode())
    assert not back["report"]["skippedGeometry"]["elements"]
    got = read_scene(back["scene"], reading=load_json("residential", "reading.json"))
    assert not got.flags
    q = got.plan
    assert len(q.levels) == len(plan.levels) and len(q.walls) == len(plan.walls)
    assert len(q.openings) == len(plan.openings)
    assert sorted((r.name, r.type, r.area_m2) for r in q.rooms) == sorted(
        (r.name, r.type, r.area_m2) for r in plan.rooms
    )
