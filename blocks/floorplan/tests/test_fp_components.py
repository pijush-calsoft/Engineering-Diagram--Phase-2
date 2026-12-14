"""Stage D1: the floor plan as a building graph (components, containment and links)."""

from collections import Counter

from test_fp_read import read, truth

from edp_contracts.artifacts.building_graph import BuildingGraph
from edp_contracts.artifacts.floor_plan import FloorPlan
from edp_floorplan.components import BUILDING, OUTSIDE, building_graph, summary
from edp_floorplan.drawing import write_dxf
from edp_floorplan.geometry import extent


def links(g: BuildingGraph, relation: str) -> set[tuple[str, str]]:
    return {(lk.source, lk.target) for lk in g.links if lk.relation == relation}


def test_every_plan_element_is_one_component_in_one_tree():
    plan = truth()
    g = building_graph(plan, "fabric://plan")
    assert g.plan_uri == "fabric://plan" and g.issues == []
    ids = [c.id for c in g.components]
    assert len(ids) == len(set(ids))
    elements = {e.id for e in (*plan.walls, *plan.openings, *plan.rooms, *plan.slabs)}
    assert elements <= set(ids)
    by_id = {c.id: c for c in g.components}
    for c in g.components:
        if c.id == BUILDING:
            assert c.parent is None
            continue
        seen = {c.id}
        p = c.parent
        while p is not None:  # every chain of parents ends at the building, with no loop
            assert p in by_id and p not in seen
            seen.add(p)
            p = by_id[p].parent
        assert BUILDING in seen
        if c.element:
            assert c.sources, c.id  # traced to the plan element's sources
    # The tree is also written as links.
    assert links(g, "contains") == {(c.parent, c.id) for c in g.components if c.parent}
    assert {c.parent for c in g.components if c.kind == "level"} == {BUILDING}
    assert by_id["ROOF"].parent == BUILDING and by_id["L1.S"].parent == "L1"


def test_a_wall_is_its_solid_parts_and_the_openings_it_hosts():
    plan = truth()
    g = building_graph(plan)
    kids: dict[str, list] = {}
    for c in g.components:
        kids.setdefault(c.parent or "", []).append(c)
    for w in plan.walls:
        parts = kids.get(w.id, [])
        solid = sum(c.attributes["length_mm"] for c in parts if c.kind == "wall_segment")
        holes = sum(c.attributes["width_mm"] for c in parts if c.kind == "opening")
        lo, hi = extent(w)
        assert abs(solid + holes - (hi - lo)) < 0.5, w.id
        assert {c.id for c in parts if c.kind == "opening"} == {o.id for o in plan.openings if o.wall == w.id}
    assert links(g, "hosts") == {(o.wall, o.id) for o in plan.openings}


def test_links_say_how_rooms_walls_openings_slabs_and_levels_are_tied():
    plan = truth()
    g = building_graph(plan)
    rooms = {r.id: r for r in plan.rooms}
    # Walls bound the rooms on their faces; outside walls bound the outside too.
    for w in plan.walls:
        bounded = {t for s, t in links(g, "bounds") if s == w.id}
        assert set(w.spaces) - {OUTSIDE} <= bounded
        assert (OUTSIDE in bounded) == w.exterior
    # Doors join two spaces, the entrance opens outside, windows light one room.
    for o in plan.openings:
        if o.kind == "window":
            assert {t for s, t in links(g, "lights") if s == o.id} == set(o.connects)
        else:
            joined = {t for s, t in links(g, "connects") if s == o.id}
            assert len(joined) == 2 and set(o.connects) <= joined
            assert (OUTSIDE in joined) == (o.kind == "entrance")
    # Rooms that share a wall are next to each other, once per pair.
    adjoins = [lk for lk in g.links if lk.relation == "adjoins"]
    assert all(lk.source < lk.target and lk.attributes["walls"] for lk in adjoins)
    # Each upper slab rests on the walls below and covers the rooms below; the roof covers the top level.
    top = max(lv.index for lv in plan.levels)
    for s in plan.slabs:
        below = s.level - 1
        if below < 0:
            assert not {t for a, t in links(g, "rests_on") if a == s.id}
            continue
        assert {t for a, t in links(g, "rests_on") if a == s.id} == {
            w.id for w in plan.walls if w.level == below
        }
        assert {t for a, t in links(g, "covers") if a == s.id} == {
            r for r in rooms if rooms[r].level == below
        }
    assert ("L1", "L0") in links(g, "rests_on") and top == 1
    # The stair rises from the ground floor to the one above.
    stairs = [(rooms[a].level, rooms[b].level) for a, b in links(g, "rises_to")]
    assert stairs == [(0, 1)]
    assert all(rooms[a].type == rooms[b].type == "stair" for a, b in links(g, "rises_to"))


def test_wall_junctions_are_corners_tees_and_one_wall_in_pieces():
    plan = truth()
    g = building_graph(plan)
    corners: Counter[int] = Counter()
    walls = {w.id: w for w in plan.walls}
    points = set()
    for lk in g.links:
        if lk.relation != "joins":
            continue
        assert walls[lk.source].level == walls[lk.target].level
        assert lk.attributes["kind"] in {"corner", "tee", "inline", "cross"}
        if lk.attributes["kind"] == "corner":
            points.add((walls[lk.source].level, tuple(lk.attributes["at"])))
    for level, _ in points:
        corners[level] += 1
    # A rectangular footprint has four outside corners on every level, and inside walls meet it in tees.
    assert corners == {0: 4, 1: 4}
    kinds = Counter(lk.attributes["kind"] for lk in g.links if lk.relation == "joins")
    assert kinds["tee"] > 0 and kinds["cross"] == 0


def test_a_read_plan_gives_the_same_graph_as_the_plan_it_was_drawn_from():
    plan = truth()
    got = read(write_dxf(plan)[0]).plan
    a, b = summary(building_graph(plan)), summary(building_graph(got))
    assert a == b and a["issues"] == 0


def test_what_does_not_fit_is_listed_and_the_graph_is_still_written():
    plan = truth()
    data = plan.model_dump()
    data["openings"][0]["wall"] = "L9.W99"  # on a wall that is not there
    data["openings"][1]["offset"] = 1e6  # past the end of its wall
    w0 = data["walls"][0]
    victim = next(s for s in w0["spaces"] if s != OUTSIDE)
    for w in data["walls"]:  # a room no wall bounds
        w["spaces"] = [s for s in w["spaces"] if s != victim]
    data["walls"][1]["spaces"].append("L0.R99")  # a room that does not exist
    bad = FloorPlan.model_validate(data)
    g = building_graph(bad)
    codes = Counter(i.code for i in g.issues)
    assert codes["OPENING_NO_WALL"] == 1 and codes["OPENING_OFF_WALL"] == 1
    assert codes["ROOM_UNBOUNDED"] == 1 and codes["UNKNOWN_SPACE"] == 1
    assert next(i for i in g.issues if i.code == "ROOM_UNBOUNDED").component == victim
    orphan = next(c for c in g.components if c.id == data["openings"][0]["id"])
    assert orphan.parent == f"L{orphan.level}"  # kept, under its level
