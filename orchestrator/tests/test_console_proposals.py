"""Stage D7 (OD-90): AI proposes, the engine disposes, the person decides, through the console API."""

import copy

from test_console_floorplan import FLAT, env, wait  # noqa: F401 - env is a fixture

DECISIONS = {"approved", "referred", "rejected"}


def designed(c, model) -> str:  # noqa: ANN001
    model.replies.append({"reply": "Here is a 2-bed flat.", "brief": FLAT})
    run_id = c.post("/api/designs/chat", json={"message": "a 2-bed flat"}).json()["run_id"]
    wait(c, run_id)
    return run_id


def test_the_engine_proposes_and_disposes_the_same_way_every_time(env):  # noqa: F811
    c, _, model = env
    run_id = designed(c, model)
    first = c.post(f"/api/designs/{run_id}/proposals", json={"depth": 2})
    assert first.status_code == 200, first.text
    p = first.json()
    assert p["dispositions"] and {d["decision"] for d in p["dispositions"]} <= DECISIONS
    # The project's start: the first run, the person's words, what they stated. The chat assumed the
    # footprint, so it is not stated; the rooms are.
    assert p["origin"]["run_id"] == run_id and p["origin"]["request"] == "a 2-bed flat"
    assert "footprint.width" not in p["origin"]["stated"] and "room:Kitchen@0.area" in p["origin"]["stated"]
    for d in p["dispositions"]:
        if d["decision"] == "approved":
            assert d["validated"] and d["verified"] and not d["costs"] and d["gains"]
            assert not d["stated_changed"]
        if d["decision"] == "rejected":
            assert d["rule"] and d["reasons"]
        if d["verified"]:
            assert len(d["deltas"]) == len(p["measures"])
    # Approved first, then referred, then rejected; ranks only on what was not rejected.
    order = [d["decision"] for d in p["dispositions"]]
    assert order == sorted(order, key=["approved", "referred", "rejected"].index)
    assert [d["rank"] for d in p["dispositions"] if d["rank"]] == list(
        range(1, 1 + sum(1 for d in order if d != "rejected"))
    )
    assert p["foresight"]["explored"] > 0 and len(p["policy"]) >= 8
    again = c.post(f"/api/designs/{run_id}/proposals", json={"depth": 2}).json()
    assert again["digest"] == p["digest"]


def test_what_the_person_fixed_or_set_aside_is_kept_and_their_own_edits_are_judged(env):  # noqa: F811
    c, _, model = env
    run_id = designed(c, model)
    p = c.post(
        f"/api/designs/{run_id}/proposals",
        json={
            "depth": 0,
            "locked": ["footprint"],
            "set_aside": ["entrance:=north"],
            "person": [["room:Kitchen@0.area:=12"], ["room:Pantry@0.area:=3"], ["rotate the house"]],
        },
    ).json()
    by_id = {d["proposal"]["id"]: d for d in p["dispositions"]}
    footprint = [d for i, d in by_id.items() if i.startswith("footprint.")]
    assert footprint and all(d["rule"] == "R2 fixed" for d in footprint)
    assert "entrance:=north" not in by_id
    assert by_id["room:Pantry@0.area:=3"]["rule"] == "R1 edits"
    assert by_id["rotate the house"]["rule"] == "R1 edits"
    mine = by_id["room:Kitchen@0.area:=12"]
    assert mine["proposal"]["source"] == "person" and mine["decision"] != "rejected"
    assert mine["changes"] == ["Kitchen (level 0): area 12 m²"]
    # Taking an edit makes it the base for the next round.
    taken = c.post(
        f"/api/designs/{run_id}/proposals", json={"depth": 0, "chosen": ["room:Kitchen@0.area:=12"]}
    )
    t = taken.json()
    assert t["chosen"] == ["room:Kitchen@0.area:=12"] and t["chosen_disposition"]["validated"]


def test_the_model_proposes_from_the_design_and_must_cite_what_it_stands_on(env):  # noqa: F811
    c, _, model = env
    run_id = designed(c, model)
    model.replies.append(
        {
            "proposals": [
                {
                    "title": "Bigger kitchen",
                    "why": "room for a table",
                    "cites": ["FP-1"],
                    "edits": ["room:Kitchen@0.area:=12"],
                },
                {
                    "title": "Made up",
                    "why": "a rule I invented",
                    "cites": ["RULE_42"],
                    "edits": ["room:Living@0.area:=30"],
                },
                {
                    "title": "No grounds",
                    "why": "just because",
                    "cites": [],
                    "edits": ["room:Bathroom@0.area:=6"],
                },
            ]
        }
    )
    p = c.post(f"/api/designs/{run_id}/proposals", json={"depth": 0, "ask_model": True}).json()
    by_title = {d["proposal"]["title"]: d for d in p["dispositions"] if d["proposal"]["source"] == "model"}
    assert by_title["Made up"]["rule"] == "R0 grounding" and "RULE_42" in by_title["Made up"]["reasons"][0]
    assert by_title["No grounds"]["rule"] == "R0 grounding"
    assert by_title["Bigger kitchen"]["rule"] != "R0 grounding" and by_title["Bigger kitchen"]["verified"]
    # The model was given the design to propose from: the start, the rules, the rooms, the engine's tree.
    sent = str(model.sent[-1])
    for key in ("asked_at_start", "you_may_cite", "engine_tree", "next_to", "min_area_m2"):
        assert key in sent


def test_the_person_accepts_and_the_change_is_a_new_run_checked_like_any_other(env):  # noqa: F811
    c, console, model = env
    run_id = designed(c, model)
    bad = c.post(
        f"/api/designs/{run_id}/accept", json={"edits": ["room:Nope@0.area:=3"], "reviewer": "architect"}
    )
    assert bad.status_code == 422
    ok = c.post(
        f"/api/designs/{run_id}/accept", json={"edits": ["room:Kitchen@0.area:=12"], "reviewer": "architect"}
    )
    assert ok.status_code == 200, ok.text
    new = ok.json()["run_id"]
    assert ok.json()["disposition"]["decision"] in {"approved", "referred"}
    view = wait(c, new)
    assert view["pipeline"] == "floor_plan"
    turns = c.get(f"/api/runs/{new}/design").json()
    assert [t["source"] for t in turns] == ["chat", "proposal"]
    assert turns[-1]["reviewer"] == "architect" and turns[-1]["edits"] == ["room:Kitchen@0.area:=12"]
    # The new run is a change: it was checked against what the first plan meant to keep.
    assert console.params[new].get("previous_intent")


def test_a_design_chat_change_is_disposed_of_by_the_engine(env):  # noqa: F811
    c, _, model = env
    run_id = designed(c, model)
    changed = copy.deepcopy(FLAT)
    changed["rooms"][1]["area_m2"] = 12
    model.replies.append({"reply": "Kitchen made bigger.", "brief": changed, "changes": ["Kitchen 12 m2"]})
    reply = c.post("/api/designs/chat", json={"message": "a bigger kitchen", "run_id": run_id}).json()
    assert reply["run_id"] and reply["engine"]["proposal"]["edits"] == ["room:Kitchen@0.area:=12"]
    assert reply["engine"]["proposal"]["source"] == "model" and reply["engine"]["decision"] in DECISIONS
    wait(c, reply["run_id"])
    assert c.get(f"/api/runs/{reply['run_id']}/design").json()[-1]["decision"] == reply["engine"]["decision"]
