"""Stage D7 (OD-90): AI proposes, the engine disposes. The edit grammar, the policy (R0 to R7), what the
person stated at the start, determinism and foresight."""

import pytest

from edp_contracts.artifacts.floor_plan import PlanBrief
from edp_floorplan.foresight import score
from edp_floorplan.proposals import (
    POLICY,
    EditError,
    apply_edit,
    assess,
    diff,
    dispose,
    grounding,
    proposal,
    propose_and_dispose,
    references,
    settled,
    stated_keys,
    touches,
)

FLAT = PlanBrief.model_validate(
    {
        "name": "2-bed flat",
        "footprint_width_m": 12,
        "footprint_depth_m": 9,
        "rooms": [
            {"name": "Living", "type": "living", "area_m2": 22},
            {"name": "Kitchen", "type": "kitchen", "area_m2": 10},
            {"name": "Bedroom 1", "type": "bedroom", "area_m2": 13},
            {"name": "Bedroom 2", "type": "bedroom", "area_m2": 10},
            {"name": "Bathroom", "type": "bathroom", "area_m2": 5},
        ],
        "assumptions": ["footprint 12 x 9 m chosen to fit the rooms"],
    }
)


@pytest.fixture(scope="module")
def base():
    return assess(FLAT)


def test_the_edit_grammar_reads_applies_and_round_trips():
    b = apply_edit(FLAT, "footprint.width:-0.5")
    assert b.footprint_width_m == 11.5 and FLAT.footprint_width_m == 12
    b = apply_edit(b, "room:Kitchen@0.area:=12")
    b = apply_edit(b, "add:wc:WC 1@0:2")
    b = apply_edit(b, "remove:Bedroom 2@0")
    assert diff(FLAT, b) == [
        "footprint.width:=11.5",
        "room:Kitchen@0.area:=12",
        "remove:Bedroom 2@0",
        "add:wc:WC 1@0:2",
    ] or sorted(diff(FLAT, b)) == sorted(
        ["footprint.width:=11.5", "room:Kitchen@0.area:=12", "remove:Bedroom 2@0", "add:wc:WC 1@0:2"]
    )
    b2 = FLAT
    for e in diff(FLAT, b):
        b2 = apply_edit(b2, e)
    assert diff(b, b2) == []
    for bad in ("rotate the house", "room:Pantry@0.area:=3", "levels:=9", "room:Kitchen@0.side:=up"):
        with pytest.raises(EditError):
            apply_edit(FLAT, bad)
    assert touches("room:Kitchen@0.area:=12") == {"room:Kitchen@0", "room:Kitchen@0.area"}
    assert "room:Bedroom 2@0.exists" in touches("remove:Bedroom 2@0")
    assert touches("footprint.depth:+0.5") == {"footprint", "footprint.depth"}


def test_what_the_person_stated_is_told_apart_from_what_the_chat_assumed():
    stated = stated_keys(FLAT)
    assert "footprint.width" not in stated  # the chat said it assumed the footprint
    assert {"room:Kitchen@0.area", "room:Living@0.exists", "levels"} <= stated
    # Once the person accepts a footprint, it is theirs: the assumption goes.
    assert settled(FLAT, ["footprint.width:-0.5"]).assumptions == []
    assert settled(FLAT, ["room:Kitchen@0.area:=12"]).assumptions == FLAT.assumptions


def test_the_policy_holds_each_proposal_to_its_rules(base):
    assert [p.split(":")[0] for p in POLICY[:8]] == [f"R{i} {w}" for i, w in enumerate(
        ["grounding", "edits", "fixed", "layout", "cross-checks", "requirements", "intent", "no gain"]
    )]  # fmt: skip
    refs = references(base)
    assert refs and all(isinstance(r, str) for r in refs)
    cite = sorted(refs)[0]
    # R0: the model must cite what it stands on, from this design.
    blind = proposal("model", ["room:Kitchen@0.area:=12"], title="bigger kitchen")
    assert dispose(blind, base).rule == "R0 grounding"
    made_up = blind.model_copy(update={"cites": ["RULE_42"]})
    assert dispose(made_up, base).rule == "R0 grounding"
    grounded = blind.model_copy(update={"cites": [cite]})
    d = dispose(grounded, base)
    assert d.rule != "R0 grounding" and d.validated and d.verified
    # The person's own proposals need no citation; R1 and R2 still hold.
    assert dispose(proposal("person", ["room:Pantry@0.area:=3"]), base).rule == "R1 edits"
    fixed = dispose(proposal("person", ["footprint.width:-0.5"]), base, locked=["footprint"])
    assert fixed.decision == "rejected" and fixed.rule == "R2 fixed"
    too_small = dispose(proposal("person", ["footprint.width:=3"]), base, requested=True)
    assert too_small.decision == "rejected" and too_small.rule == "R3 layout"


def test_changing_what_was_asked_for_at_the_start_is_never_approved(base):
    stated = stated_keys(FLAT)
    d = dispose(proposal("engine", ["room:Kitchen@0.area:=14"]), base, stated=stated)
    assert d.decision != "approved"
    if d.decision == "referred":
        assert d.stated_changed and any("asked for at the start" in r for r in d.reasons)
    free = dispose(proposal("engine", ["footprint.depth:-0.5"]), base, stated=stated)
    assert not free.stated_changed


def test_proposals_are_the_same_every_time_and_foresight_looks_ahead():
    intent = assess(FLAT).run.intent
    kw = dict(previous=intent, origin=intent, stated=stated_keys(FLAT), depth=2)
    one = propose_and_dispose("run-1", FLAT, **kw)
    two = propose_and_dispose("run-1", FLAT, **kw)
    assert one.digest == two.digest and len(one.dispositions) >= 3
    order = [d.decision for d in one.dispositions]
    assert order == sorted(order, key=["approved", "referred", "rejected"].index)
    assert one.foresight is not None and one.foresight.explored > 0
    assert one.foresight.paths
    for path in one.foresight.paths:
        assert len(path.edits) >= 2 and path.disposition.decision != "rejected"
    # The best path is better than the current design at every step; the others are trade-offs, referred.
    keys = [m.key for m in one.measures]
    now = score({m.key: m.value for m in one.measures})
    best = one.foresight.paths[0]
    assert best.disposition.decision == "approved"
    assert all(score(dict(zip(keys, s.values, strict=True))) < now for s in best.steps)
    # Fixing the footprint takes every footprint move out of the tree and the list.
    fixed = propose_and_dispose("run-1", FLAT, locked=["footprint"], **kw)
    assert all(
        d.rule == "R2 fixed"
        for d in fixed.dispositions
        if any(e.startswith("footprint") for e in d.proposal.edits)
    )
    assert fixed.foresight is None or all(
        not e.startswith("footprint") for p in fixed.foresight.paths for e in p.edits
    )


def test_the_model_is_given_the_design_and_its_proposals_are_disposed_of_like_any_other():
    seen: list[str] = []

    def model(context: str):
        seen.append(context)
        return [
            proposal("model", ["room:Kitchen@0.area:=12"], title="bigger kitchen").model_copy(
                update={"cites": ["FP-1"]}
            ),
            proposal("model", ["room:Living@0.area:=30"], title="made up").model_copy(
                update={"cites": ["X-9"]}
            ),
        ]

    out = propose_and_dispose("run-1", FLAT, depth=0, model=model, origin_request="a 2-bed flat")
    for key in ("asked_at_start", "you_may_cite", "engine_tree", "next_to", "load_path", "rules"):
        assert f'"{key}"' in seen[0]
    by = {d.proposal.title: d for d in out.dispositions if d.proposal.source == "model"}
    assert by["made up"].rule == "R0 grounding"
    assert by["bigger kitchen"].rule != "R0 grounding"
    assert grounding(assess(FLAT), out) == grounding(assess(FLAT), out)
