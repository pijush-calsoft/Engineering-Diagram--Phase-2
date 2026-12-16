"""Stage D5: the pack's rule base, checked against the pack and applied to a plan."""

import json
import shutil
from pathlib import Path

import pytest
from test_fp_outputs import SRC, MemoryStore
from test_fp_read import HOUSE, truth

from edp_contracts import Artifact, BlockRequest
from edp_contracts.artifacts.domain_knowledge import DomainKnowledge
from edp_contracts.artifacts.floor_plan import PlanBrief
from edp_floorplan import FloorPlanDesign
from edp_floorplan.components import building_graph, level_id
from edp_floorplan.flows import building_flows
from edp_floorplan.intent import design_intent
from edp_floorplan.knowledge import domain_knowledge, load_pack, unit_of_key
from edp_floorplan.pack import REPO_PACKS, load_json
from edp_floorplan.rules import check_rules


@pytest.fixture()
def pack(tmp_path, monkeypatch):
    """An editable copy of the residential pack: ``edit(file, fn)`` changes one of its files."""
    root = tmp_path / "packs"
    shutil.copytree(REPO_PACKS / "residential", root / "residential")
    monkeypatch.setenv("EDP_DOMAIN_PACKS", str(root))

    def edit(filename: str, fn) -> None:  # noqa: ANN001
        path: Path = root / "residential" / filename
        data = json.loads(path.read_text(encoding="utf-8"))
        fn(data)
        path.write_text(json.dumps(data), encoding="utf-8")

    edit.root = root / "residential"  # type: ignore[attr-defined]
    return edit


def codes(dk: DomainKnowledge) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for i in dk.issues:
        out.setdefault(i.code, []).append(i.at or "")
    return out


def test_the_residential_rule_base_describes_every_value_and_its_relations_hold():
    dk = domain_knowledge(load_pack("residential"), truth())
    assert dk.issues == [], [i.message for i in dk.issues]
    # No code is chosen: no rule cites a clause, and the pack says so.
    assert dk.code.status == "not chosen" and dk.code.decision == "OD-80"
    assert all(r.clause is None for r in dk.rules)
    # Every value in rules.json is a rule with its unit and reason, traced to its row.
    rules = {r.id: r for r in dk.rules}
    bed = rules["min_area_m2.bedroom"]
    assert (
        bed.value == 7.5 and bed.unit == "m2" and bed.why and bed.source.handle == "rules.min_area_m2.bedroom"
    )
    assert rules["min_door_width_mm"].unit == "mm" and rules["access.reachable"].comparison == "exists"
    # Relations between files are worked out on the values.
    rel = {r.id: r for r in dk.relations}
    assert rel["door_meets_rule"].holds and rel["door_meets_rule"].statement == "900 ≥ 800"
    assert rel["height_meets_rule"].statement == "2800 ≥ 2400"
    assert rel["private_types_agree"].statement == "bathroom, bedroom, wc"
    assert all(r.holds for r in dk.relations)
    # A value the pack already compared with a code keeps that as a reference, not as a clause.
    imposed = next(s for s in dk.settings if s.at == "structure.json:loads_kN_m2.imposed_floor")
    assert imposed.value == 2.0 and imposed.unit == "kN/m2" and "EN 1991-1-1" in imposed.reference


def test_each_rule_applies_to_the_parts_of_the_plan_it_names():
    plan = truth()
    dk = domain_knowledge(load_pack("residential"), plan)
    rules = {r.id: r for r in dk.rules}
    bedrooms = sorted(r.id for r in plan.rooms if r.type == "bedroom")
    assert sorted(rules["min_area_m2.bedroom"].parts) == bedrooms
    assert sorted(rules["access.bedroom_private"].parts) == bedrooms
    assert set(rules["min_door_width_mm"].parts) == {o.id for o in plan.openings if o.kind == "door"}
    assert rules["min_entrance_width_mm"].parts == [o.id for o in plan.openings if o.kind == "entrance"]
    assert rules["min_clear_height_mm"].parts == [level_id(lv.index) for lv in plan.levels]
    daylight = {r.id for r in plan.rooms if r.type in {"living", "dining", "kitchen", "bedroom", "study"}}
    assert set(rules["min_window_to_floor"].parts) == daylight
    # Room types list the rules that apply to them.
    types = {t.type: t for t in dk.room_types}
    assert (
        "access.bedroom_private" in types["bedroom"].rules and "min_window_to_floor" not in types["wc"].rules
    )
    assert types["wc"].wet and types["wc"].private and not types["wc"].habitable


def test_a_pack_edit_that_breaks_a_relation_is_found(pack):
    pack("layout.json", lambda d: d["settings"].update(door_width=750))
    pack("flows.json", lambda d: d["routes"].update(private_types=["bedroom", "bathroom"]))
    dk = domain_knowledge(load_pack("residential"), truth())
    rel = {r.id: r for r in dk.relations}
    assert rel["door_meets_rule"].holds is False and rel["door_meets_rule"].statement == "750 ≥ 800"
    assert rel["private_types_agree"].holds is False and "lacks wc" in rel["private_types_agree"].detail
    assert sorted(codes(dk)["RELATION_BROKEN"]) == ["door_meets_rule", "private_types_agree"]


def test_values_nothing_describes_and_descriptions_of_nothing_are_found(pack):
    pack("layout.json", lambda d: d["settings"].update(skirting_mm=100))
    pack("rules.json", lambda d: d["rules"]["min_area_m2"].update(sauna=4.0))
    pack("rules.json", lambda d: d["rules"].update(min_landing_mm=900))

    def knowledge(d: dict) -> None:
        strip = next(s for s in d["settings"] if s["at"] == "flows.json:foundations.strip_projection_mm")
        strip["unit"] = "m"
        d["settings"].append(
            {"at": "layout.json:settings.gone_mm", "unit": "mm", "means": "x", "used_by": []}
        )
        d["room_types"]["sauna_room"] = {"name": "x", "habitable": True, "private": False, "wet": True,
                                          "daylight": "none"}  # fmt: skip

    pack("knowledge.json", knowledge)
    found = codes(domain_knowledge(load_pack("residential"), truth()))
    assert found["SETTING_UNDESCRIBED"] == ["layout.json:settings.skirting_mm"]
    assert found["SETTING_MISSING"] == ["layout.json:settings.gone_mm"]
    assert found["UNIT_MISMATCH"] == ["flows.json:foundations.strip_projection_mm"]
    assert found["UNKNOWN_ROOM_TYPE"] == ["rules.json:rules.min_area_m2"]
    assert found["RULE_UNDESCRIBED"] == ["rules.min_landing_mm"]
    assert found["ROOM_TYPE_UNRULED"] == ["sauna_room"]
    assert unit_of_key("density_kN_m3") == "kN/m3" and unit_of_key("min_width_m") == "m"


def test_rule_results_and_rule_intents_carry_the_reason_from_the_rule_base():
    plan = truth()
    dk = domain_knowledge(load_pack("residential"), plan)
    checks = check_rules(plan, load_json("residential", "rules.json"), "mem://plan", dk)
    area = next(r for r in checks.results if r.rule == "min_area_m2.bedroom")
    assert area.category == "space" and area.why.startswith("a room too small") and area.clause is None
    assert all(r.why for r in checks.results), [r.rule for r in checks.results if not r.why]
    g = building_graph(plan)
    f = building_flows(
        plan, g, load_json("residential", "structure.json"), load_json("residential", "flows.json")
    )
    brief = PlanBrief.model_validate(HOUSE)
    di = design_intent(plan, g, f, load_json("residential", "rules.json"), brief, SRC, knowledge=dk)
    intent = next(i for i in di.intents if i.id == "min_area:Bedroom 1@1")
    assert intent.why == "the pack's least area for a bedroom: " + dk_rule(dk, "min_area_m2.bedroom")


def dk_rule(dk: DomainKnowledge, rid: str) -> str:
    return next(r.why for r in dk.rules if r.id == rid)


def test_the_block_writes_the_rule_base_and_stops_when_the_pack_contradicts_itself(pack):
    store = MemoryStore()
    store.files["mem://in/brief.json"] = json.dumps(HOUSE).encode()
    art = Artifact(kind="floor_plan_brief", uri="mem://in/brief.json", schema_version="0.1.0", sources=[SRC])
    ok = FloorPlanDesign(store).run(BlockRequest(run_id="r1", inputs=[art]))
    kuri = next(a.uri for a in ok.outputs if a.kind == "domain_knowledge")
    dk = DomainKnowledge.model_validate_json(store.files[kuri])
    assert ok.metrics["knowledge"]["relations_holding"] == len(dk.relations) and dk.plan_uri
    assert not any(f.code in {"PACK_INCONSISTENT", "KNOWLEDGE_NOTES"} for f in ok.flags)
    # A door narrower than the door rule in the layout's settings stops the run.
    pack("layout.json", lambda d: d["settings"].update(door_width=750))
    bad = FloorPlanDesign(store).run(BlockRequest(run_id="r2", inputs=[art]))
    flag = next(f for f in bad.flags if f.code == "PACK_INCONSISTENT")
    assert flag.severity == "review" and "750 ≥ 800" in flag.message and bad.status == "needs_review"
    # Without knowledge.json the run says so and goes on.
    (pack.root / "knowledge.json").unlink()  # type: ignore[attr-defined]
    bare = FloorPlanDesign(store).run(BlockRequest(run_id="r3", inputs=[art]))
    assert any(f.code == "KNOWLEDGE_SKIPPED" for f in bare.flags)
    assert "domain_knowledge" not in {a.kind for a in bare.outputs}
    assert "design_intent" in {a.kind for a in bare.outputs}
