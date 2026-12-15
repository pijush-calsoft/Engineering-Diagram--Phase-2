"""Stage D2: the plan's load path, walking routes and dependencies."""

import json
import shutil
from collections import defaultdict

from test_fp_outputs import BRIEF, SRC, MemoryStore
from test_fp_read import read, truth

from edp_contracts import Artifact, BlockRequest
from edp_contracts.artifacts.building_flows import BuildingFlows
from edp_contracts.artifacts.floor_plan import FloorPlan
from edp_floorplan import FloorPlanDesign
from edp_floorplan.components import OUTSIDE, building_graph
from edp_floorplan.drawing import write_dxf
from edp_floorplan.flows import building_flows, summary
from edp_floorplan.pack import REPO_PACKS, load_json

STRUCTURE = load_json("residential", "structure.json")
FLOWS = load_json("residential", "flows.json")


def flows_of(plan: FloorPlan) -> BuildingFlows:
    return building_flows(plan, building_graph(plan), STRUCTURE, FLOWS)


def out_of(f: BuildingFlows) -> dict[str, float]:
    out: dict[str, float] = defaultdict(float)
    for t in f.transfers:
        out[t.source] += t.load_kN
    return out


def test_every_load_reaches_the_foundations_and_each_part_passes_on_what_it_holds():
    plan = truth()
    f = flows_of(plan)
    assert f.balance.applied_kN > 0 and abs(f.balance.difference_kN) < 1e-6
    out = out_of(f)
    for ld in f.loads:
        assert abs(ld.own_kN + ld.received_kN - ld.total_kN) < 2e-3, ld
        if ld.component.startswith(("F.", "PF")):
            assert ld.component not in out  # foundations pass nothing on
        else:
            assert abs(out[ld.component] - ld.total_kN) < 0.05, ld.component  # walls, beams, columns, slabs
    # Every ground-floor wall has a strip foundation under it carrying its whole load.
    loads = {ld.component: ld for ld in f.loads}
    for w in plan.walls:
        if w.level == 0:
            assert abs(loads[f"F.{w.id}"].total_kN - loads[w.id].total_kN) < 2e-3
    # Every opening has a lintel longer than the opening.
    lintels = {m.host: m for m in f.members if m.kind == "lintel"}
    assert set(lintels) == {o.id for o in plan.openings}
    for o in plan.openings:
        assert lintels[o.id].attributes["length_mm"] > o.width


def test_slab_panels_span_one_way_or_two_ways_and_the_stair_is_an_opening():
    plan = truth()
    f = flows_of(plan)
    rooms = {r.id: r for r in plan.rooms}
    for p in f.panels:
        r = rooms[p.room]
        xs, ys = [q[0] for q in r.polygon], [q[1] for q in r.polygon]
        dx, dy = max(xs) - min(xs), max(ys) - min(ys)
        if p.to == "ground":
            assert p.span == "none" and p.slab == "L0.S"
        elif p.span == "none":
            assert r.type == "stair" and p.load_kN == 0  # the floor over a stair has a hole for it
        else:
            assert (p.span == "one_way") == (max(dx, dy) / min(dx, dy) >= 2.0)
            assert abs(p.load_kN - p.q_kN_m2 * p.area_m2) < 0.05
    roof_q = {p.q_kN_m2 for p in f.panels if p.slab == "ROOF"}
    floor_q = {p.q_kN_m2 for p in f.panels if p.slab == "L1.S"}
    assert roof_q and floor_q and max(roof_q) < min(floor_q)  # a roof carries less imposed load


def test_a_wall_with_nothing_under_it_gets_a_beam_and_a_beam_with_nothing_under_it_gets_columns():
    plan = truth()
    f = flows_of(plan)
    beams = [m for m in f.members if m.kind == "beam"]
    assert beams and any(i.code == "WALL_ON_BEAM" for i in f.issues)
    beam = beams[0]
    # Take away the ground-floor walls the beam ends rest on: columns carry it down to pad foundations.
    ends = {t.target for t in f.transfers if t.source == beam.id}
    data = plan.model_dump()
    data["walls"] = [w for w in data["walls"] if w["id"] not in ends]
    data["openings"] = [o for o in data["openings"] if o["wall"] not in ends]
    g = flows_of(FloorPlan.model_validate(data))
    kinds = {m.kind for m in g.members}
    assert {"column", "pad_foundation"} <= kinds
    assert any(i.code == "COLUMN_INFERRED" for i in g.issues)
    assert abs(g.balance.difference_kN) < 1e-6  # the load still all arrives


def test_every_room_has_a_route_from_the_entrance_through_doors_and_stairs():
    plan = truth()
    f = flows_of(plan)
    g = building_graph(plan)
    joined: dict[str, set[str]] = defaultdict(set)
    for lk in g.links:
        if lk.relation == "connects":
            joined[lk.source].add(lk.target)
    assert {r.room for r in f.routes} == {r.id for r in plan.rooms}
    for r in f.routes:
        assert r.spaces[0] == OUTSIDE and r.spaces[-1] == r.room and r.distance_m > 0
        doors = [d for d in r.doors if not d.startswith("stair:")]
        assert joined[doors[0]] >= {OUTSIDE, r.spaces[1]}  # in through an entrance
        for d in doors:
            assert len(joined[d] & set(r.spaces)) == 2, (r.room, d)
    upstairs = [r for r in f.routes if r.room.startswith("L1.")]
    assert upstairs and all(any(d.startswith("stair:") for d in r.doors) for r in upstairs)
    assert f.door_use[f.routes[0].doors[0]] == len(f.routes)  # one entrance: every route uses it


def test_routes_avoid_private_rooms_and_say_when_they_cannot():
    plan = truth()
    f = flows_of(plan)
    assert not [i for i in f.issues if i.code.startswith(("ROUTE_THROUGH", "ROOM_UNREACHABLE"))]
    # Make the room every ground-floor route passes through a bedroom: the routes now go through it.
    hub = f.routes[1].spaces[2]
    data = plan.model_dump()
    for r in data["rooms"]:
        if r["id"] == hub:
            r["type"] = "bedroom"
    g = flows_of(FloorPlan.model_validate(data))
    through = [i for i in g.issues if i.code == "ROUTE_THROUGH_PRIVATE"]
    assert through and all(hub in r.through_private for r in g.routes if r.through_private)
    # A room with no door to it cannot be reached.
    lonely = next(r for r in plan.rooms if r.level == 0 and r.type != "stair" and r.id != hub)
    data = plan.model_dump()
    data["openings"] = [
        o for o in data["openings"] if lonely.id not in o["connects"] or o["kind"] == "window"
    ]
    h = flows_of(FloorPlan.model_validate(data))
    assert any(i.code == "ROOM_UNREACHABLE" and i.component == lonely.id for i in h.issues)


def test_a_change_reaches_what_depends_on_it_and_on_down_the_load_path():
    plan = truth()
    f = flows_of(plan)
    top = [w.id for w in plan.walls if w.level == 1]
    roof = set(f.impact["ROOF"])
    assert roof & set(top)  # the walls that carry the roof
    assert any(x.startswith("F.") for x in roof)  # and on down to the foundations
    ground = next(w for w in plan.walls if w.level == 0)
    assert f"F.{ground.id}" in f.impact[ground.id]
    window = next(o for o in plan.openings if o.kind == "window")
    assert set(window.connects) - {OUTSIDE} <= set(f.impact[window.id])
    kinds = {d.kind for d in f.dependencies}
    assert kinds == {"geometry", "load", "support", "circulation", "daylight"}


def test_a_read_plan_gives_the_same_flows_as_the_plan_it_was_drawn_from():
    plan = truth()
    got = read(write_dxf(plan)[0]).plan
    a, b = summary(flows_of(plan)), summary(flows_of(got))
    assert a == b


def test_the_block_writes_flows_and_says_so_when_the_pack_has_no_flow_settings(tmp_path, monkeypatch):
    store = MemoryStore()
    store.files["mem://in/brief.json"] = json.dumps(BRIEF).encode()
    art = Artifact(kind="floor_plan_brief", uri="mem://in/brief.json", schema_version="0.1.0", sources=[SRC])
    result = FloorPlanDesign(store).run(BlockRequest(run_id="r1", inputs=[art]))
    kinds = {a.kind: a for a in result.outputs}
    flows = BuildingFlows.model_validate_json(store.files[kinds["building_flows"].uri])
    assert flows.graph_uri == kinds["building_graph"].uri and flows.routes
    assert result.metrics["flows"]["balance_kN"] == 0.0
    packs = tmp_path / "packs"
    shutil.copytree(REPO_PACKS / "residential", packs / "residential")
    (packs / "residential" / "flows.json").unlink()
    monkeypatch.setenv("EDP_DOMAIN_PACKS", str(packs))
    result = FloorPlanDesign(store).run(BlockRequest(run_id="r2", inputs=[art]))
    assert "building_flows" not in {a.kind for a in result.outputs}
    assert any(f.code == "FLOWS_SKIPPED" for f in result.flags)
