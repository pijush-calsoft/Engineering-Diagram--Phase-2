"""Stage D6: a floor-plan run verified against its requirements, and its results against one another."""

import re
import shutil
from pathlib import Path

from test_fp_outputs import MemoryStore
from test_fp_read import read, truth

from edp_contracts import Artifact, BlockRequest
from edp_contracts.artifacts.design_intent import IntentChange
from edp_contracts.artifacts.verification import Verification
from edp_floorplan import FloorPlanVerify
from edp_floorplan.drawing import write_dxf
from edp_floorplan.pack import REPO_PACKS, load_json
from edp_floorplan.verify import Run, analyse, cross_checks, verify

REQUIREMENTS = load_json("residential", "requirements.json")
REPO = Path(__file__).resolve().parents[3]


def failed(run: Run) -> set[str]:
    return {c.id for c in cross_checks(run) if c.passed is False}


def test_cross_checks_hold_on_a_designed_and_a_read_plan():
    plan = truth()
    for run in (analyse(plan), analyse(read(write_dxf(plan)[0]).plan, plan_uri="mem://read")):
        v = verify(run, REQUIREMENTS)
        assert {c.id: c.passed for c in v.cross_checks} == dict.fromkeys(
            ["graph.parts", "plan.same", "areas.total", "loads.balance", "build.once", "build.after",
             "rules.cover", "parts.known", "sources.all", "slabs.solver", "space.agree"], True
        )  # fmt: skip
        assert all(c.checked > 0 for c in v.cross_checks)
        verdicts = {r.id: r.verdict for r in v.requirements}
        # The generated house meets every design requirement it gives evidence for.
        assert {r for r, x in verdicts.items() if x == "met"} >= {
            f"FP-{i}" for i in (1, 2, 3, 4, 5, 6, 7, 8, 9)
        }
        assert verdicts["FP-10"] == "not_applicable"  # not a change
        assert verdicts["FP-13"] == "not_evidenced"  # checked by the validation suite, not per run
        assert "floorplan_vv" in next(r.note for r in v.requirements if r.id == "FP-13")
        assert v.summary["not_met"] == 0 and v.summary["cross_checks_failed"] == 0


def test_a_result_that_disagrees_with_the_plan_fails_its_cross_check():
    def broken(change) -> set[str]:  # noqa: ANN001
        run = analyse(truth())
        change(run)
        return failed(run)

    def drop_part(r: Run) -> None:
        assert r.graph is not None
        r.graph.components = [
            c for c in r.graph.components if c.kind != "opening" or c.id != r.plan.openings[0].id
        ]

    def lose_area(r: Run) -> None:
        assert r.checks is not None
        r.checks.quantities["total_net_area_m2"] += 5

    def lose_load(r: Run) -> None:
        assert r.flows is not None
        r.flows.balance.foundations_kN -= 50

    def drop_task(r: Run) -> None:
        assert r.sequence is not None
        r.sequence.tasks = [t for t in r.sequence.tasks if t.part != r.plan.walls[0].id]

    def start_early(r: Run) -> None:
        assert r.sequence is not None
        t = next(t for t in r.sequence.tasks if t.after and t.start_day > 1)
        t.start_day = 0.0

    def drop_rule_result(r: Run) -> None:
        assert r.checks is not None
        r.checks.results = r.checks.results[1:]

    def other_plan(r: Run) -> None:
        assert r.flows is not None
        r.flows.plan_uri = "mem://another-plan"

    def solver_off(r: Run) -> None:
        assert r.slabs is not None
        r.slabs.panels[0].deflection_mm = r.slabs.panels[0].navier_mm * 2

    def no_source(r: Run) -> None:
        r.plan.rooms[0].sources = []

    assert broken(drop_part) == {"graph.parts", "parts.known"}
    assert broken(lose_area) == {"areas.total"}
    assert broken(lose_load) == {"loads.balance"}
    assert broken(drop_task) == {"build.once", "build.after"}  # what waited for it waits for nothing
    assert broken(start_early) == {"build.after"}
    assert broken(drop_rule_result) == {"rules.cover"}
    assert broken(other_plan) == {"plan.same"}
    assert broken(solver_off) == {"slabs.solver"}
    assert broken(no_source) == {"sources.all"}


def test_requirements_follow_their_evidence():
    run = analyse(truth())
    assert run.checks is not None and run.intent is not None
    small = next(r for r in run.checks.results if r.rule.startswith("min_area_m2."))
    small.passed = False
    run.intent.previous_uri = "mem://earlier"
    run.intent.changes = [
        IntentChange(intent="area:Kitchen@0", statement="Kitchen keeps its area", verdict="broken",
                     before="12 m²", after="9 m²")
    ]  # fmt: skip
    req = {r.id: r for r in verify(run, REQUIREMENTS).requirements}
    assert req["FP-1"].verdict == "not_met"
    assert [e.ref for e in req["FP-1"].evidence if not e.passed] == [f"{small.rule}@{small.element}"]
    assert req["FP-10"].verdict == "not_met" and "Kitchen keeps its area" in req["FP-10"].evidence[0].message
    assert req["FP-2"].verdict == "met"  # the rest are untouched


def test_every_requirement_names_tests_that_exist():
    reqs = REQUIREMENTS.data["requirements"]
    assert len({r["id"] for r in reqs}) == len(reqs)
    for r in reqs:
        assert r["tests"], r["id"]
        for t in r["tests"]:
            path, name = t.split("::")
            text = (REPO / path).read_text(encoding="utf-8")
            assert re.search(rf"^def {name}\(", text, re.M), t
        if r.get("validated_by"):
            assert (REPO / r["validated_by"]).is_file()


def test_the_block_writes_the_verification_and_stops_when_results_disagree(tmp_path, monkeypatch):
    run = analyse(truth(), plan_uri="mem://in/floor_plan.json")
    store = MemoryStore()
    inputs = []
    for kind, art in (
        ("floor_plan", run.plan), ("building_graph", run.graph), ("building_flows", run.flows),
        ("build_sequence", run.sequence), ("design_intent", run.intent), ("domain_knowledge", run.knowledge),
        ("plan_checks", run.checks), ("slab_checks", run.slabs), ("spatial_model", run.space),
    ):  # fmt: skip
        assert art is not None
        uri = "mem://in/floor_plan.json" if kind == "floor_plan" else f"mem://in/{kind}.json"
        store.files[uri] = art.model_dump_json().encode()
        inputs.append(Artifact(kind=kind, uri=uri, schema_version="0.1.0", sources=[]))
    result = FloorPlanVerify(store).run(BlockRequest(run_id="r1", inputs=inputs))
    assert result.status == "ok" and not {f.code for f in result.flags}
    v = Verification.model_validate_json(store.files[result.outputs[0].uri])
    assert v.summary["cross_checks_passed"] == 11 and result.metrics["met"] == v.summary["met"]
    # A result that disagrees with the plan stops the run.
    assert run.flows is not None
    run.flows.balance.foundations_kN -= 50
    store.files["mem://in/building_flows.json"] = run.flows.model_dump_json().encode()
    result = FloorPlanVerify(store).run(BlockRequest(run_id="r2", inputs=inputs))
    assert result.status == "needs_review"
    flag = next(f for f in result.flags if f.code == "CROSS_CHECK_FAILED")
    assert flag.severity == "review" and "foundations" in flag.message
    # Without requirements in the pack only the cross-checks run.
    packs = tmp_path / "packs"
    shutil.copytree(REPO_PACKS / "residential", packs / "residential")
    (packs / "residential" / "requirements.json").unlink()
    monkeypatch.setenv("EDP_DOMAIN_PACKS", str(packs))
    result = FloorPlanVerify(store).run(BlockRequest(run_id="r3", inputs=inputs[:1]))
    assert result.status == "ok"
    assert {f.code for f in result.flags} == {"REQUIREMENTS_SKIPPED"}
    v = Verification.model_validate_json(store.files[result.outputs[0].uri])
    assert (
        v.requirements == [] and v.summary["cross_checks_passed"] == 2
    )  # the plan alone: sources, same plan
