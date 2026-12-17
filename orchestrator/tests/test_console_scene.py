"""Stage D9 (OD-92): a plan edited in 3D in Pascal Editor's scene, judged by the engine and run as a change;
a plan out to IFC by Pascal's exporter and back in by its converter."""

import copy

import pytest
from test_console_floorplan import FLAT, env, wait  # noqa: F401 - env is a fixture

from edp_floorplan import pascal

pytestmark = pytest.mark.skipif(not pascal.available(), reason="needs Node.js and a build of pascal/")


def modelled(c, model) -> str:  # noqa: ANN001
    """A designed flat, its review stops approved until Pascal has modelled it (the 3D step)."""
    model.replies.append({"reply": "Here is a 2-bed flat.", "brief": FLAT})
    run_id = c.post("/api/designs/chat", json={"message": "a 2-bed flat"}).json()["run_id"]
    for _ in range(8):
        view = wait(c, run_id)
        if any(a["kind"] == "spatial_model" for a in view["artifacts"]):
            return run_id
        last = view["status"]["results"][-1]["block"]
        c.post(
            f"/api/runs/{run_id}/review", json={"decision": "approve", "reviewer": "architect", "block": last}
        )
    raise AssertionError("the run never reached the 3D step")


def test_a_plan_edited_in_3d_is_judged_then_run_as_a_change(env):  # noqa: F811
    c, _, model = env
    run_id = modelled(c, model)
    scene = c.get(f"/api/runs/{run_id}/scene").json()
    nodes = scene["nodes"]
    assert scene["rootNodeIds"] and {"wall", "zone", "door", "slab", "level"} <= {
        n["type"] for n in nodes.values()
    }
    # The scene as loaded changes nothing.
    same = c.post(f"/api/runs/{run_id}/scene/check", json={"scene": scene}).json()
    assert same["disposition"]["decision"] == "rejected" and same["disposition"]["rule"] == "R1 edits"
    # Slide an inner door 300 mm along its wall, as the editor would.
    edited = copy.deepcopy(scene)
    door = next(
        n for n in edited["nodes"].values()
        if n["type"] == "door" and n["metadata"]["edp"]["kind"] == "door"
    )  # fmt: skip
    ours = door["metadata"]["edp"]["id"]
    door["position"][0] = round(door["position"][0] + 0.3, 4)
    got = c.post(f"/api/runs/{run_id}/scene/check", json={"scene": edited}).json()
    d = got["disposition"]
    assert d["decision"] in ("approved", "referred") and d["validated"] and d["verified"]
    assert d["proposal"]["edits"] == [f"scene:{ours}:moved"] and d["proposal"]["source"] == "person"
    assert not got["added"] and not got["removed"]
    # Accepting needs a reviewer; then a change run reads the scene and checks it like any plan.
    assert c.post(f"/api/runs/{run_id}/scene/accept", json={"scene": edited}).status_code == 422
    accepted = c.post(f"/api/runs/{run_id}/scene/accept", json={"scene": edited, "reviewer": "architect"})
    assert accepted.status_code == 200, accepted.text
    new = accepted.json()["run_id"]
    view = wait(c, new)
    assert view["pipeline"] == "floor_plan_read" and view["parent"] == run_id
    plan_uri = {a["kind"]: a["uri"] for a in view["artifacts"]}["floor_plan"]
    plan = c.get("/api/artifact", params={"uri": plan_uri}).json()
    before = c.get(
        "/api/artifact",
        params={
            "uri": {a["kind"]: a["uri"] for a in c.get(f"/api/runs/{run_id}").json()["artifacts"]}[
                "floor_plan"
            ]
        },
    ).json()  # noqa: E501
    moved = {o["id"]: o["offset"] for o in plan["openings"]}[ours]
    assert abs(moved - {o["id"]: o["offset"] for o in before["openings"]}[ours] - 300) < 1
    assert {r["id"] for r in plan["rooms"]} == {r["id"] for r in before["rooms"]}
    assert b"SECTION" in c.get(f"/api/runs/{new}/plan.dxf").content[:200]
    # A scene that is not one is refused.
    assert c.post(f"/api/runs/{run_id}/scene/check", json={"scene": {"nodes": {}}}).status_code == 422


def test_a_plan_goes_out_as_ifc_and_comes_back(env):  # noqa: F811
    c, _, model = env
    run_id = modelled(c, model)
    before = c.get(
        "/api/artifact",
        params={
            "uri": {a["kind"]: a["uri"] for a in c.get(f"/api/runs/{run_id}").json()["artifacts"]}[
                "floor_plan"
            ]
        },
    ).json()
    ifc = c.get(f"/api/runs/{run_id}/plan.ifc")
    assert ifc.status_code == 200 and ifc.content.startswith(b"ISO-10303-21;")
    assert b"FILE_SCHEMA(('IFC4" in ifc.content[:2000] and ifc.content.count(b"IFCWALL") >= len(
        before["walls"]
    )
    assert c.get(f"/api/runs/{run_id}/plan.ifc").content == ifc.content  # the same plan, the same file
    started = c.post(
        "/api/runs", params={"pipeline": "floor_plan_read"}, files={"file": ("flat.ifc", ifc.content)}
    )
    assert started.status_code == 200, started.text
    view = wait(c, started.json()["run_id"])
    assert view["status"]["results"][0]["block"] == "fp_read"
    plan_uri = {a["kind"]: a["uri"] for a in view["artifacts"]}["floor_plan"]
    plan = c.get("/api/artifact", params={"uri": plan_uri}).json()
    assert sorted((r["name"], r["type"], r["area_m2"]) for r in plan["rooms"]) == sorted(
        (r["name"], r["type"], r["area_m2"]) for r in before["rooms"]
    )
    assert len(plan["walls"]) == len(before["walls"]) and len(plan["openings"]) == len(before["openings"])
