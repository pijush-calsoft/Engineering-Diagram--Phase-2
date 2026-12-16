"""Stage D4: design intent, kept as checks and checked again on every change."""

import copy
import json

from test_fp_outputs import SRC, MemoryStore
from test_fp_read import HOUSE, read, truth

from edp_contracts import Artifact, BlockRequest
from edp_contracts.artifacts.design_intent import DesignIntent
from edp_contracts.artifacts.floor_plan import PlanBrief
from edp_floorplan import FloorPlanDesign
from edp_floorplan.components import building_graph
from edp_floorplan.drawing import write_dxf
from edp_floorplan.flows import building_flows
from edp_floorplan.intent import design_intent
from edp_floorplan.layout import layout
from edp_floorplan.pack import load_json, load_layout

STRUCTURE = load_json("residential", "structure.json")
FLOWS = load_json("residential", "flows.json")
RULES = load_json("residential", "rules.json")
LAYOUT = load_layout()


def intent_of(h: dict, previous: DesignIntent | None = None, plan=None) -> DesignIntent:  # noqa: ANN001
    brief = PlanBrief.model_validate(h)
    plan = plan or layout(brief, LAYOUT, SRC)[0]
    g = building_graph(plan)
    f = building_flows(plan, g, STRUCTURE, FLOWS)
    return design_intent(plan, g, f, RULES, brief, SRC, LAYOUT["target_area_tolerance"], previous)


def changed(fn) -> dict:  # noqa: ANN001
    h = copy.deepcopy(HOUSE)
    fn(h)
    return h


def verdicts(di: DesignIntent) -> dict[str, str]:
    return {c.intent: c.verdict for c in di.changes}


def test_intents_come_from_the_brief_the_rules_and_the_plan_and_hold_on_it():
    di = intent_of(HOUSE)
    ids = {i.id: i for i in di.intents}
    # The brief: the footprint, storeys, every room asked for, its area and side.
    assert {"footprint", "levels", "exists:Living room@0", "area:Living room@0", "side:Living room@0"} <= set(
        ids
    )
    assert (
        ids["area:Living room@0"].origin == "brief" and ids["area:Living room@0"].source.handle == "rooms[0]"
    )
    # The pack's rules, each traced to its setting.
    assert ids["min_area:Bedroom 1@1"].source.handle == "rules.min_area_m2.bedroom"
    assert ids["door:Living room@0|outside"].check.params["min_mm"] == 850
    # The plan as it stands: routes, the stair, walls on walls, no columns, load in balance.
    assert {"reach:Bathroom@1", "private:Bathroom@1", "stair:Stair@0", "no_columns", "balance"} <= set(ids)
    assert any(i.startswith("support:1:") for i in ids)
    # A wall over a wall is named by the rooms it separates, not by where it is.
    assert "support:1:Bedroom 1@1|Hall@1" in ids
    assert all(i.status == "holds" for i in di.intents), [i.id for i in di.intents if i.status != "holds"]
    assert di.changes == []


def test_a_change_keeps_what_it_does_not_touch_and_says_what_was_asked_for():
    before = intent_of(HOUSE)
    wider = intent_of(changed(lambda h: h.update(footprint_width_m=11)), before)
    v = verdicts(wider)
    assert v["footprint"] == "changed_by_request"
    # Walls moved with the footprint, but each still separates the same rooms and still stands on a wall.
    assert v["support:1:Bedroom 1@1|Hall@1"] == "kept"
    assert set(v.values()) <= {"kept", "changed_by_request"}


def test_a_change_that_breaks_an_intent_says_which_and_by_how_much():
    before = intent_of(HOUSE)
    # Facing the living room north squeezes it below the 32 m² the brief asked for.
    north = intent_of(changed(lambda h: h["rooms"][0].update(side="north")), before)
    c = next(c for c in north.changes if c.intent == "area:Living room@0")
    # (39.8 to 25.6 m² before stage D8 gave the stair room Pascal's U-shaped stair, 4.76 by 2.2 m)
    assert c.verdict == "broken" and c.before == "34.3 m²" and c.after == "22.0 m²"
    assert verdicts(north)["side:Living room@0"] == "changed_by_request"
    # A narrower house leaves the dining room under the pack's least area.
    narrow = intent_of(changed(lambda h: h.update(footprint_width_m=8)), before)
    assert verdicts(narrow)["min_area:Dining@0"] == "broken"
    # Another bedroom upstairs puts a second wall on a beam.
    more = intent_of(
        changed(lambda h: h["rooms"].append({"name": "Bedroom 3", "type": "bedroom", "level": 1})), before
    )
    assert verdicts(more)["walls_on_beams"] == "broken"
    assert verdicts(more)["exists:Bedroom 3@1"] == "new"


def test_what_the_request_took_away_is_not_reported_as_broken():
    before = intent_of(HOUSE)
    no_wc = intent_of(changed(lambda h: h["rooms"].pop(2)), before)
    v = verdicts(no_wc)
    assert v["exists:WC@0"] == "dropped_by_request"
    gone = [c for c in no_wc.changes if c.verdict == "gone"]
    assert gone and all(
        c.note == "WC is no longer in the brief at that storey" for c in gone if "WC" in c.intent
    )
    assert "broken" not in v.values()


def test_only_intents_that_held_are_carried_into_a_change():
    before = intent_of(HOUSE)
    before.intents[0] = before.intents[0].model_copy(update={"status": "broken"})
    after = intent_of(HOUSE, before)
    assert before.intents[0].id not in {c.intent for c in after.changes if c.verdict != "new"}
    assert {c.verdict for c in after.changes} <= {"kept", "new"}


def test_a_read_plan_holds_the_same_intents_as_the_plan_it_was_drawn_from():
    plan = truth()
    got = read(write_dxf(plan)[0]).plan
    drawn = intent_of(HOUSE, plan=plan)
    read_back = design_intent(
        got, building_graph(got), building_flows(got, building_graph(got), STRUCTURE, FLOWS), RULES,
        previous=drawn,
    )  # fmt: skip
    # Without the brief only the rules and the plan's own intents are derived; every one carries over.
    v = verdicts(read_back)
    plan_side = {i.id for i in drawn.intents if i.origin != "brief"}
    assert plan_side and all(v[i] == "kept" for i in plan_side), {
        i: v[i] for i in plan_side if v[i] != "kept"
    }


def test_the_block_writes_the_intent_and_stops_when_a_change_breaks_one():
    store = MemoryStore()
    store.files["mem://in/brief.json"] = json.dumps(HOUSE).encode()
    art = Artifact(kind="floor_plan_brief", uri="mem://in/brief.json", schema_version="0.1.0", sources=[SRC])
    first = FloorPlanDesign(store).run(BlockRequest(run_id="r1", inputs=[art]))
    iuri = next(a.uri for a in first.outputs if a.kind == "design_intent")
    di = DesignIntent.model_validate_json(store.files[iuri])
    assert first.metrics["intent"]["intents"] == len(di.intents)
    assert not any(f.code == "INTENT_BROKEN" for f in first.flags)
    north = changed(lambda h: h["rooms"][0].update(side="north"))
    store.files["mem://in/brief2.json"] = json.dumps(north).encode()
    art2 = art.model_copy(update={"uri": "mem://in/brief2.json"})
    second = FloorPlanDesign(store).run(
        BlockRequest(run_id="r2", inputs=[art2], params={"previous_intent": iuri})
    )
    flag = next(f for f in second.flags if f.code == "INTENT_BROKEN")
    assert flag.severity == "review" and "Living room (Ground floor) has the 32 m² asked for" in flag.message
    assert second.status == "needs_review"
    # An earlier intent that cannot be read is said, and the run goes on.
    third = FloorPlanDesign(store).run(
        BlockRequest(run_id="r3", inputs=[art], params={"previous_intent": "mem://missing.json"})
    )
    assert any(f.code == "PREVIOUS_INTENT_UNREAD" for f in third.flags)
    assert any(a.kind == "design_intent" for a in third.outputs)
