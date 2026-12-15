"""Stage D3: the order a floor plan is designed in and built in."""

import copy
import json
import shutil

from test_fp_outputs import BRIEF, SRC, MemoryStore
from test_fp_read import read, truth

from edp_contracts import Artifact, BlockRequest
from edp_contracts.artifacts.build_sequence import BuildSequence
from edp_contracts.artifacts.building_flows import LoadTransfer
from edp_floorplan import FloorPlanDesign
from edp_floorplan.components import building_graph
from edp_floorplan.drawing import write_dxf
from edp_floorplan.flows import building_flows
from edp_floorplan.pack import REPO_PACKS, PackJson, load_json
from edp_floorplan.sequence import SET_OUT, build_sequence, summary, task_id

STRUCTURE = load_json("residential", "structure.json")
FLOWS = load_json("residential", "flows.json")
SEQUENCE = load_json("residential", "sequence.json")


def sequence_of(plan, pack: PackJson = SEQUENCE, flows=None) -> BuildSequence:  # noqa: ANN001
    g = building_graph(plan)
    f = flows or building_flows(plan, g, STRUCTURE, FLOWS)
    return build_sequence(plan, g, f, pack)


def test_what_carries_a_load_is_built_before_what_it_carries():
    plan = truth()
    g = building_graph(plan)
    f = building_flows(plan, g, STRUCTURE, FLOWS)
    seq = build_sequence(plan, g, f, SEQUENCE)
    tasks = {t.id: t for t in seq.tasks}
    assert seq.issues == []
    # Every wall, opening, room, slab and inferred member is built by exactly one task.
    parts = [t.part for t in seq.tasks if t.part]
    assert len(parts) == len(set(parts))
    expected = {e.id for e in (*plan.walls, *plan.openings, *plan.rooms, *plan.slabs)} | {
        m.id for m in f.members
    }
    assert set(parts) == expected
    # The load path read upwards.
    for tr in f.transfers:
        carried, carrier = tasks[task_id(tr.source)], tasks[task_id(tr.target)]
        assert carrier.step < carried.step, (tr.source, tr.target)
        assert carrier.finish_day <= carried.start_day + 1e-6, (tr.source, tr.target)


def test_the_schedule_keeps_every_link_and_the_critical_path_runs_from_start_to_end():
    seq = sequence_of(truth())
    tasks = {t.id: t for t in seq.tasks}
    for t in seq.tasks:
        assert abs(t.finish_day - t.start_day - t.duration_days) < 0.02
        for a in t.after:
            assert tasks[a.task].finish_day + a.lag_days <= t.start_day + 0.02, (t.id, a.task)
        assert (t.float_days == 0) == t.critical
    assert seq.total_days == max(t.finish_day for t in seq.tasks)
    path = [tasks[i] for i in seq.critical_path]
    assert path[0].id == SET_OUT and path[-1].finish_day == seq.total_days
    for before, after in zip(path, path[1:], strict=False):
        assert before.id in {a.task for a in after.after}
    # Stages run in order: foundations, ground slab, each storey's walls and the slab over it, doors and
    # windows, fit-out; no task waits on a later stage.
    names = [s.name for s in sorted(seq.stages, key=lambda s: s.order)]
    assert names[:3] == ["Setting out", "Foundations", "Ground slab"]
    assert names[-2:] == ["Doors and windows", "Fit-out"]
    assert names.index("Walls and columns, Ground floor") < names.index("Roof slab")
    starts = [s.start_day for s in sorted(seq.stages, key=lambda s: s.order)]
    assert starts == sorted(starts)


def test_site_conventions_add_their_links_and_can_be_turned_off():
    plan = truth()
    seq = sequence_of(plan)
    tasks = {t.id: t for t in seq.tasks}
    found = [t.id for t in seq.tasks if t.kind == "foundation"]
    ground = tasks[task_id("L0.S")]
    assert set(found) <= {a.task for a in ground.after}
    wall = next(t for t in seq.tasks if t.kind == "wall" and t.level == 1)
    on_slab = next(a for a in wall.after if a.task == task_id("L1.S"))
    assert on_slab.kind == "convention" and on_slab.lag_days == 7  # nothing on a new slab for the curing wait
    door = next(t for t in seq.tasks if t.kind == "opening")
    assert task_id("ROOF") in {a.task for a in door.after}
    room = tasks[task_id(plan.rooms[0].id)]
    walls = {w.id for w in plan.walls if plan.rooms[0].id in w.spaces}
    assert {task_id(w) for w in walls} <= {a.task for a in room.after}
    # Doors and windows no longer wait for the roof: they can go in sooner, and the end comes no later.
    data = copy.deepcopy(SEQUENCE.data)
    data["conventions"]["openings_after_roof"] = False
    off = sequence_of(plan, PackJson(SEQUENCE.path, "edited", data))
    door_off = next(t for t in off.tasks if t.id == door.id)
    assert task_id("ROOF") not in {a.task for a in door_off.after}
    assert door_off.start_day < door.start_day and off.total_days <= seq.total_days


def test_design_phases_hold_every_part_once_and_loops_run_back_to_an_earlier_phase():
    plan = truth()
    seq = sequence_of(plan)
    order = {p.id: p.order for p in seq.design_phases}
    held = [c for p in seq.design_phases for c in p.components]
    assert len(held) == len(set(held))
    assert {w.id for w in plan.walls} | {r.id for r in plan.rooms} | {"ROOF"} <= set(held)
    assert [p.id for p in seq.design_phases] == [
        "spaces",
        "enclosure",
        "openings",
        "floors",
        "load_path",
        "foundations",
    ]
    assert seq.design_loops and all(
        order[lp.source_phase] > order[lp.target_phase] for lp in seq.design_loops
    )
    back = next(
        lp for lp in seq.design_loops if lp.source_phase == "floors" and lp.target_phase == "enclosure"
    )
    assert "load" in back.kinds and back.count > 0


def test_a_loop_in_the_order_is_reported_and_every_task_still_gets_a_place():
    plan = truth()
    g = building_graph(plan)
    f = building_flows(plan, g, STRUCTURE, FLOWS)
    wall = next(w for w in plan.walls if w.level == 0)
    bad = f.model_copy(deep=True)
    bad.transfers.append(LoadTransfer(source=f"F.{wall.id}", target=wall.id, load_kN=1.0, how="made up"))
    seq = build_sequence(plan, g, bad, SEQUENCE)
    assert any(i.code == "ORDER_CYCLE" for i in seq.issues)
    assert len(seq.tasks) == len(sequence_of(plan).tasks)


def test_a_read_plan_gives_the_same_order_as_the_plan_it_was_drawn_from():
    plan = truth()
    got = read(write_dxf(plan)[0]).plan
    assert summary(sequence_of(plan)) == summary(sequence_of(got))


def test_the_block_writes_the_order_and_says_so_when_the_pack_has_no_sequence(tmp_path, monkeypatch):
    store = MemoryStore()
    store.files["mem://in/brief.json"] = json.dumps(BRIEF).encode()
    art = Artifact(kind="floor_plan_brief", uri="mem://in/brief.json", schema_version="0.1.0", sources=[SRC])
    result = FloorPlanDesign(store).run(BlockRequest(run_id="r1", inputs=[art]))
    kinds = {a.kind: a for a in result.outputs}
    seq = BuildSequence.model_validate_json(store.files[kinds["build_sequence"].uri])
    assert seq.flows_uri == kinds["building_flows"].uri and seq.total_days > 0
    assert result.metrics["sequence"]["tasks"] == len(seq.tasks)
    packs = tmp_path / "packs"
    shutil.copytree(REPO_PACKS / "residential", packs / "residential")
    (packs / "residential" / "sequence.json").unlink()
    monkeypatch.setenv("EDP_DOMAIN_PACKS", str(packs))
    result = FloorPlanDesign(store).run(BlockRequest(run_id="r2", inputs=[art]))
    assert "build_sequence" not in {a.kind for a in result.outputs}
    assert "building_flows" in {a.kind for a in result.outputs}
    assert any(f.code == "SEQUENCE_SKIPPED" for f in result.flags)
