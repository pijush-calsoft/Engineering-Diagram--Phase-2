import json

import pytest

from edp_b6_solvers import calculix
from edp_contracts import Artifact, BlockRequest, SourceLocator
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief, PlanChecks, SlabChecks
from edp_contracts.artifacts.report import Report
from edp_floorplan import FloorPlanChecks, PlanReport, SlabCheck, layout, load_layout
from edp_floorplan.pack import load_json
from edp_floorplan.report import compose
from edp_floorplan.rules import check_rules
from edp_floorplan.structure import calculix_solver, check_slabs, navier, settings

SRC = SourceLocator(file_id="brief-sha", version="c1", handle="brief", confidence=1.0)
HOUSE = {
    "name": "3-bed house",
    "footprint_width_m": 10,
    "footprint_depth_m": 9,
    "levels": 2,
    "entrance_side": "south",
    "rooms": [
        {"name": "Living and kitchen", "type": "living", "area_m2": 32, "side": "south"},
        {"name": "Dining", "type": "dining", "area_m2": 10},
        {"name": "WC", "type": "wc"},
        {"name": "Bedroom 1", "type": "bedroom", "area_m2": 14, "level": 1},
        {"name": "Bedroom 2", "type": "bedroom", "area_m2": 11, "level": 1},
        {"name": "Bedroom 3", "type": "bedroom", "area_m2": 9, "level": 1},
        {"name": "Bathroom", "type": "bathroom", "area_m2": 6, "level": 1},
    ],
    "assumptions": ["footprint 10 x 9 m chosen to fit the rooms"],
}


def plan_of(brief: dict) -> FloorPlan:
    return layout(PlanBrief.model_validate(brief), load_layout(), SRC)[0]


def rules() -> object:
    return load_json("residential", "rules.json")


def fake_solver(a, b, h, q, s):  # noqa: ANN001, ANN201 - the CalculiX stand-in: thin plate plus 5 %
    return navier(a, b, h, q, s.E, s.nu) * 1.05, 99, "fake"


# --- rules ---------------------------------------------------------------------------------------------


def test_generated_house_meets_every_illustrative_rule():
    checks = check_rules(plan_of(HOUSE), rules(), "mem://plan")
    assert checks.failed == 0, [r.message for r in checks.results if not r.passed]
    kinds = {r.rule.split(".")[0] for r in checks.results}
    assert {"min_area_m2", "min_width_m", "min_door_width_mm", "min_window_to_floor"} <= kinds
    assert {"min_clear_height_mm", "access"} <= kinds
    assert all(r.sources and r.sources[-1].handle.startswith("rules.") for r in checks.results)
    assert checks.quantities["total_gross_area_m2"] == 180.0


def test_small_rooms_narrow_doors_and_a_bedroom_through_a_bedroom_fail():
    plan = plan_of(
        {
            "name": "tight",
            "footprint_width_m": 7,
            "footprint_depth_m": 4,
            "rooms": [{"name": "Bed A", "type": "bedroom"}, {"name": "Bed B", "type": "bedroom"}],
        }
    )
    # One row: the rooms are joined door to door, so the entrance opens into one bedroom.
    door = next(o for o in plan.openings if o.kind == "door")
    plan.openings[plan.openings.index(door)] = door.model_copy(update={"width": 700.0})
    checks = check_rules(plan, rules(), "mem://plan")
    failed = {(r.rule, r.element) for r in checks.results if not r.passed}
    rules_failed = {r for r, _ in failed}
    assert "min_door_width_mm" in rules_failed
    assert "access.bedroom_private" in rules_failed  # the inner bedroom is reached through the outer one
    assert "access.wet_room" in rules_failed  # bedrooms but no bathroom or WC
    door_result = next(r for r in checks.results if r.rule == "min_door_width_mm")
    assert door_result.value == 700.0 and door_result.limit == 800.0 and door_result.unit == "mm"


def test_a_room_with_no_door_is_unreachable():
    plan = plan_of(HOUSE)
    bed = next(r for r in plan.rooms if r.name == "Bedroom 3")
    plan.openings = [o for o in plan.openings if not (o.kind == "door" and bed.id in o.connects)]
    checks = check_rules(plan, rules(), "mem://plan")
    assert any(r.rule == "access.reachable" and r.element == bed.id and not r.passed for r in checks.results)


# --- slabs ---------------------------------------------------------------------------------------------


def test_navier_matches_the_square_plate_coefficient():
    # Timoshenko and Woinowsky-Krieger, Table 8: square simply supported plate, w = 0.00406 q a^4 / D.
    a, h, q, E, nu = 4000.0, 200.0, 0.008, 31000.0, 0.2
    D = E * h**3 / (12 * (1 - nu**2))
    assert navier(a, a, h, q, E, nu) == pytest.approx(0.00406 * q * a**4 / D, rel=2e-3)


def test_slab_panels_cover_every_room_below_each_slab():
    plan = plan_of(HOUSE)
    out = check_slabs(plan, load_json("residential", "structure.json"), "mem://plan", fake_solver)
    below_slab1 = [r for r in plan.rooms if r.level == 0 and r.type != "stair"]
    below_roof = [r for r in plan.rooms if r.level == 1 and r.type != "stair"]
    assert len(out.panels) == len(below_slab1) + len(below_roof)
    assert len(out.skipped) == 2  # the stair on each level
    s = settings(load_json("residential", "structure.json"))
    for p in out.panels:
        assert p.method == "calculix" and p.elements == 99
        assert p.deflection_mm == pytest.approx(p.navier_mm * 1.05, rel=1e-3, abs=2e-4)  # 4 decimals kept
        assert p.limit_mm == pytest.approx(min(p.span_x_mm, p.span_y_mm) / s.span_ratio, abs=0.01)
        assert p.margin == pytest.approx(p.limit_mm / p.deflection_mm, rel=1e-2)  # from the unrounded value
        roof = p.level == len(plan.levels)
        imposed = s.imposed_roof if roof else s.imposed_floor
        assert p.load_kN_m2 == pytest.approx(s.density * p.thickness_mm / 1000 + s.finishes + imposed)
        # Effective span: clear span plus min(h/2, t/2) at each support (EN 1992-1-1 5.3.2.2).
        room = next(r for r in plan.rooms if r.id == p.room)
        xs = [q[0] for q in room.polygon]
        assert p.span_x_mm == pytest.approx(max(xs) - min(xs) + 2 * min(p.thickness_mm / 2, 50.0), abs=0.2)


def test_without_a_solver_the_thin_plate_solution_is_used():
    plan = plan_of(HOUSE)
    out = check_slabs(plan, load_json("residential", "structure.json"), "mem://plan", lambda *a: None)
    assert {p.method for p in out.panels} == {"navier"}
    assert all(p.deflection_mm == p.navier_mm for p in out.panels)


@pytest.mark.skipif(calculix.ccx_path() is None, reason="CalculiX not installed (setup guide §3a)")
def test_calculix_panel_agrees_with_the_thin_plate_solution():
    s = settings(load_json("residential", "structure.json"))
    solve = calculix_solver()
    assert solve is not None
    for a, b, h in [(4000.0, 6000.0, 200.0), (3000.0, 9000.0, 150.0)]:
        q = 0.008
        w, n, _ = solve(a, b, h, q, s)
        thin = navier(a, b, h, q, s.E, s.nu)
        # A thick plate deflects a little more than a thin one (shear): within 0 to 8 %.
        assert thin <= w <= thin * 1.08, (a, b, h, w, thin)
        assert n > 0


# --- report --------------------------------------------------------------------------------------------


def documents() -> tuple[dict, dict, dict]:
    plan = plan_of(HOUSE)
    checks = check_rules(plan, rules(), "mem://plan")
    slabs = check_slabs(plan, load_json("residential", "structure.json"), "mem://plan", fake_solver)
    return (
        json.loads(plan.model_dump_json()),
        json.loads(checks.model_dump_json()),
        json.loads(slabs.model_dump_json()),
    )


def test_report_numbers_all_trace_to_the_run_store():
    plan, checks, slabs = documents()
    composed = compose("r1", plan, checks, slabs, HOUSE)
    assert composed.problems == []
    keys = [s.key for s in composed.report.sections]
    assert keys == ["summary", "inputs", "model", "margins", "flags", "assumptions"]
    text = " ".join(s.text for s in composed.report.sections)
    assert "C25/30" in text and "footprint 10 x 9 m chosen" in text and "Bedroom 3" in text
    assert len(composed.report.claims) > 20
    # Each skipped stair panel is named with its level, so two stairs are not one line said twice.
    assert len(slabs["skipped"]) == 2
    for lv in plan["levels"]:
        assert f"Not checked: Stair ({lv['name']}): stair panels are not checked." in text


def test_a_changed_number_is_refused_by_the_fact_check():
    plan, checks, slabs = documents()
    composed = compose("r1", plan, checks, slabs, HOUSE)
    bad = composed.report.model_copy(deep=True)
    bad.sections[0].text = bad.sections[0].text.replace("180", "190")
    from edp_b8_report.factcheck import RunStore, check

    store = RunStore({"floor_plan": plan, "plan_checks": checks, "slab_checks": slabs})
    assert any("190" in p for p in check(bad, store, composed.identifiers))


class MemoryStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, uri: str) -> bytes:
        return self.files[uri]

    def write(self, run_id: str, block: str, name: str, data: bytes) -> str:
        uri = f"mem://{run_id}/{block}.{name}"
        self.files[uri] = data
        return uri


def test_blocks_run_in_order_and_end_in_a_sign_off_stop():
    from edp_floorplan import FloorPlanDesign

    store = MemoryStore()
    store.files["mem://in/brief.json"] = json.dumps(HOUSE).encode()
    uri = "mem://in/brief.json"
    brief = Artifact(kind="floor_plan_brief", uri=uri, schema_version="0.1.0", sources=[SRC])
    arts = [brief]
    blocks = [
        FloorPlanDesign(store),
        FloorPlanChecks(store),
        SlabCheck(store, fake_solver),
        PlanReport(store),
    ]
    results = []
    for blk in blocks:
        latest = {a.kind: a for a in arts if a.kind in blk.accepts}
        r = blk.run(BlockRequest(run_id="r1", inputs=list(latest.values())))
        results.append(r)
        arts += r.outputs
    design, checks, slabs, report = results
    assert design.status == "needs_review"  # the brief's assumption
    assert checks.status == "ok" and checks.metrics["failed"] == 0
    assert slabs.status == "ok" and slabs.metrics["panels"] == 9  # 4 rooms below level 1, 5 below the roof
    assert report.status == "needs_review" and report.flags[0].code == "SIGN_OFF_REQUIRED"
    kinds = {a.kind for a in report.outputs}
    assert kinds == {"report", "docx", "pdf"}
    pdf = next(a for a in report.outputs if a.kind == "pdf")
    assert store.files[pdf.uri][:4] == b"%PDF"
    PlanChecks.model_validate_json(store.files[next(a for a in checks.outputs).uri])
    SlabChecks.model_validate_json(store.files[next(a for a in slabs.outputs).uri])
    meta = report.metrics["document_meta"]
    assert meta["title"] == "Floor-plan report: 3-bed house"
    report_json = store.files[next(a for a in report.outputs if a.kind == "report").uri]
    signer = PlanReport(store)
    docx, pdf_bytes, line = signer.render_signed(report_json, meta, "structural engineer", "2026-12-02")
    assert line.startswith("Signed off by structural engineer on 2026-12-02") and pdf_bytes[:4] == b"%PDF"
    assert Report.model_validate_json(report_json).run_id == "r1"


def test_slab_over_its_limit_stops_for_review():
    store = MemoryStore()
    plan = plan_of(HOUSE)
    store.files["mem://p/plan.json"] = plan.model_dump_json().encode()
    art = Artifact(kind="floor_plan", uri="mem://p/plan.json", schema_version="0.1.0", sources=[SRC])
    sag = SlabCheck(store, lambda a, b, h, q, s: (min(a, b) / 100, 1, "fake"))  # twice past span/250
    r = sag.run(BlockRequest(run_id="r2", inputs=[art]))
    assert r.status == "needs_review" and any(f.code == "DEFLECTION_OVER_LIMIT" for f in r.flags)
