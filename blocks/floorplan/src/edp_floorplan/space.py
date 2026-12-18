"""The plan in three dimensions (stage D8, OD-91): Pascal Editor's checks and ours, side by side.

Ours run on the plan itself and need nothing else: each room as a volume (floor, ceiling, clear height),
rooms standing over rooms, and which rooms ``building_flows``' routes reach. Pascal's run on the plan written
as a Pascal scene (``pascal.py``), through its vendored code in ``pascal/``: stair sizing and shape (its U
preset in the stair room), the opening each stair cuts in the floor above, headroom, its own self-check of
the scene and its walking graph; and, on its polygon helpers, rooms over rooms, clear heights and door and
window heads under beams.

Where both measure the same thing (clear heights, rooms over rooms, which rooms can be walked to), an
``Agreement`` says whether they agree. Pascal leads where its rules are the stronger (stairs, openings,
headroom); the layout leads on where rooms are, and Pascal's results are held to it (an opening reaching
past its stair room is a finding). When Node.js or the adapter's build is missing, ours run alone and the
model says so (``engine`` is None)."""

from __future__ import annotations

from typing import Any

from edp_contracts.artifacts.building_flows import BuildingFlows
from edp_contracts.artifacts.floor_plan import FloorPlan, Room
from edp_contracts.artifacts.spatial_model import (
    Agreement,
    Finding,
    Space,
    SpatialModel,
    Stack,
    Stair,
    Walk,
)
from edp_floorplan import pascal
from edp_floorplan.pack import LayoutPack, PackJson
from edp_floorplan.plangeom import overlap_area

ENGINE = f"pascal-core {pascal.PASCAL_CORE} @d1b6ab78"
HEIGHT_TOLERANCE_MM = 1.0
AREA_TOLERANCE_M2 = 0.01


def _area(poly: list[tuple[float, float]]) -> float:
    n = len(poly)
    return (
        abs(sum(poly[k][0] * poly[(k + 1) % n][1] - poly[(k + 1) % n][0] * poly[k][1] for k in range(n))) / 2
    )


def _bbox(r: Room) -> tuple[float, float, float, float]:
    xs, ys = [p[0] for p in r.polygon], [p[1] for p in r.polygon]
    return min(xs), min(ys), max(xs), max(ys)


def _overlap_m2(a: Room, b: Room) -> float:
    """The floor two rooms share in plan, by their outlines (an L-shaped room shares only what it covers)."""
    return overlap_area(a.polygon, b.polygon) / 1e6


# --- ours ----------------------------------------------------------------------------------------------


def our_spaces(plan: FloorPlan) -> list[Space]:
    """Each room from its level's floor to the underside of the slab over it."""
    levels = {lv.index: lv for lv in plan.levels}
    slabs = {s.level: s for s in plan.slabs}
    out = []
    for r in sorted(plan.rooms, key=lambda r: (r.level, r.id)):
        lv = levels[r.level]
        above = slabs.get(r.level + 1)
        ceiling = (above.top - above.thickness) if above else None
        area = _area(r.polygon) / 1e6
        clear = None if ceiling is None else ceiling - lv.elevation
        out.append(
            Space(
                room=r.id,
                name=r.name,
                level=r.level,
                floor_mm=lv.elevation,
                ceiling_mm=ceiling,
                clear_height_mm=clear,
                area_m2=round(area, 3),
                volume_m3=None if clear is None else round(area * clear / 1000, 3),
            )
        )
    return out


def our_stacks(plan: FloorPlan, kinds: dict[str, dict[str, Any]], min_overlap_m2: float) -> list[Stack]:
    """Rooms over rooms on the level under them, by their plan outlines."""
    out = []
    for up in plan.rooms:
        for low in plan.rooms:
            if low.level != up.level - 1:
                continue
            shared = _overlap_m2(up, low)
            if shared >= min_overlap_m2:
                out.append(
                    Stack(
                        upper=up.id,
                        lower=low.id,
                        overlap_m2=round(shared, 3),
                        upper_wet=bool(kinds.get(up.type, {}).get("wet")),
                        lower_wet=bool(kinds.get(low.type, {}).get("wet")),
                        lower_habitable=bool(kinds.get(low.type, {}).get("habitable")),
                    )
                )
    return sorted(out, key=lambda s: (s.upper, s.lower))


def stacking_findings(plan: FloorPlan, stacks: list[Stack], space: PackJson) -> list[Finding]:
    rule = space.data.get("stacking", {})
    rooms = {r.id: r for r in plan.rooms}
    out = []
    wet_up = {s.upper for s in stacks if s.upper_wet}
    for s in stacks:
        if s.upper_wet and s.lower_habitable and rule.get("wet_over_habitable") == "review":
            out.append(
                Finding(
                    source="edp",
                    code="WET_OVER_HABITABLE",
                    message=f"{rooms[s.upper].name} (level {rooms[s.upper].level}) stands over "
                    f"{rooms[s.lower].name}, a habitable room ({s.overlap_m2:g} m² shared): water and noise "
                    "over it",
                    parts=[s.upper, s.lower],
                )
            )
    if rule.get("wet_over_dry") == "review":
        for up in sorted(wet_up):
            if not any(s.upper == up and s.lower_wet for s in stacks):
                out.append(
                    Finding(
                        source="edp",
                        code="WET_OVER_DRY",
                        message=f"{rooms[up].name} (level {rooms[up].level}) has no wet room under it: "
                        "its drains "
                        "run sideways through the floor",
                        parts=[up],
                    )
                )
    return out


# --- Pascal's -------------------------------------------------------------------------------------------


def _stairs(a: dict[str, Any], plan: FloorPlan) -> list[Stair]:
    rooms = {r.id: r for r in plan.rooms}
    shaped = {s["edp"].get("id"): s for s in a["shaped"]}
    openings = {o["stair_edp"].get("id"): o for o in a["openings"]}
    out = []
    for s in a["stairs"]:
        rid = s["edp"].get("id")
        if rid not in rooms:
            continue
        sh = shaped.get(rid, {})
        op = openings.get(rid)
        risers = [f["count"] for f in s["flights"]]
        riser = s["total_rise"] / s["riser_count"] if s["riser_count"] else 0.0
        going = next((f["going"] for f in s["flights"] if f["going"]), 0.0)
        out.append(
            Stair(
                room=rid,
                level=rooms[rid].level,
                to_level=rooms[rid].level + 1,
                layout=sh.get("layout", "straight"),
                turn=sh.get("turn"),
                flights=risers,
                riser_mm=round(riser * 1000, 1),
                going_mm=round(going * 1000, 1),
                comfort_mm=round((2 * riser + going) * 1000, 1),
                headroom_mm=None
                if s["headroom"]["minimum"] is None
                else round(s["headroom"]["minimum"] * 1000, 1),
                diagnostics=[d["code"] for d in s["diagnostics"]],
                opening=None
                if op is None
                else [(round(x * 1000, 1), round(-z * 1000, 1)) for x, z in op["polygon"]],
                opening_m2=0.0 if op is None else round(op["area"], 3),
                opening_outside_room_m2=0.0 if op is None else round(op["outside_planned"], 3),
            )
        )
    return out


def _pascal_findings(a: dict[str, Any], stairs: list[Stair], space: PackJson) -> list[Finding]:
    out = []
    for i in (a.get("verify") or {}).get("issues", []):
        out.append(Finding(source="pascal", code=i["type"].upper(), message=i["message"]))
    for i in (a.get("circulation") or {}).get("issues", []):
        out.append(Finding(source="pascal", code=i["type"].upper(), message=i["message"]))
    for s in stairs:
        for d in s.diagnostics:
            out.append(
                Finding(
                    source="pascal",
                    code=f"STAIR_{d.upper().replace('-', '_')}",
                    message=f"The stair in {s.room}: Pascal's {d} is not met "
                    f"(risers {s.riser_mm:g} mm, goings {s.going_mm:g} mm, headroom {s.headroom_mm} mm)",
                    parts=[s.room],
                )
            )
        if s.opening_outside_room_m2 > float(space.data.get("opening_outside_room_m2", 0.05)):
            out.append(
                Finding(
                    source="pascal",
                    code="STAIR_OPENING_PAST_ROOM",
                    message=f"The opening over the stair in {s.room} reaches "
                    f"{s.opening_outside_room_m2:g} m² past "
                    "its stair room, into a neighbouring room",
                    parts=[s.room],
                )
            )
    for un in a["shaped"]:
        if un.get("unfit"):
            out.append(
                Finding(
                    source="pascal",
                    code="STAIR_SHAPE_UNFIT",
                    message=f"Pascal's U-shaped stair fits no way in {un['edp'].get('id')}: "
                    f"{'; '.join(un['unfit'])}",
                    parts=[un["edp"].get("id", "")],
                )
            )
    for h in a["heads_under_beams"]:
        if h["head"] > h["soffit"] + 1e-6:
            out.append(
                Finding(
                    source="edp",
                    code="HEAD_ABOVE_BEAM",
                    message=f"The head of {h['opening_edp'].get('id')} ({h['head'] * 1000:.0f} mm) "
                    "is above the soffit of "
                    f"beam {h['beam_edp'].get('id')} ({h['soffit'] * 1000:.0f} mm)",
                    parts=[h["opening_edp"].get("id", ""), h["beam_edp"].get("id", "")],
                )
            )
    return out


# --- both -----------------------------------------------------------------------------------------------


def _agree_heights(ours: list[Space], a: dict[str, Any] | None) -> Agreement:
    s = "Each room's clear height is the same by our plan and by Pascal's scene"
    if a is None:
        return Agreement(id="space.clear_height", statement=s, agree=None, detail="Pascal did not run")
    theirs = {c["edp"].get("id"): c["clear"] for c in a["clear_heights"]}
    off, n = [], 0
    for sp in ours:
        if sp.clear_height_mm is None or theirs.get(sp.room) is None:
            continue
        n += 1
        if abs(sp.clear_height_mm - theirs[sp.room] * 1000) > HEIGHT_TOLERANCE_MM:
            off.append(f"{sp.room}: {sp.clear_height_mm:g} against {theirs[sp.room] * 1000:g} mm")
    return Agreement(
        id="space.clear_height", statement=s, agree=not off, detail="; ".join(off[:5]), checked=n
    )


def _agree_stacks(ours: list[Stack], a: dict[str, Any] | None) -> Agreement:
    s = (
        "The same rooms stand over the same rooms, sharing the same area, "
        "by our plan and by Pascal's polygons"
    )
    if a is None:
        return Agreement(id="space.stacks", statement=s, agree=None, detail="Pascal did not run")
    theirs = {(t["upper_edp"].get("id"), t["lower_edp"].get("id")): t["overlap"] for t in a["stacks"]}
    mine = {(t.upper, t.lower): t.overlap_m2 for t in ours}
    off = [f"{u} over {lo}: only ours" for (u, lo) in mine.keys() - theirs.keys()]
    off += [f"{u} over {lo}: only Pascal's" for (u, lo) in theirs.keys() - mine.keys()]
    off += [
        f"{u} over {lo}: {mine[(u, lo)]:g} against {theirs[(u, lo)]:.3f} m²"
        for (u, lo) in mine.keys() & theirs.keys()
        if abs(mine[(u, lo)] - theirs[(u, lo)]) > AREA_TOLERANCE_M2
    ]
    return Agreement(
        id="space.stacks", statement=s, agree=not off, detail="; ".join(sorted(off)[:5]), checked=len(mine)
    )


def walks(plan: FloorPlan, flows: BuildingFlows | None, a: dict[str, Any] | None) -> list[Walk]:
    ours = None if flows is None or not flows.routes else {r.room for r in flows.routes}
    theirs = None
    if a is not None and a.get("circulation"):
        theirs = {
            n["edp"].get("id") for n in a["circulation"]["nodes"] if n["kind"] == "room" and n["reached"]
        }
    return [
        Walk(
            room=r.id,
            pascal=None if theirs is None else r.id in theirs,
            ours=None if ours is None else r.id in ours,
        )
        for r in sorted(plan.rooms, key=lambda r: r.id)
    ]


def _agree_walks(ws: list[Walk]) -> Agreement:
    s = "The rooms our walking routes reach are the rooms Pascal's walking graph reaches"
    both = [w for w in ws if w.pascal is not None and w.ours is not None]
    if not both:
        return Agreement(id="space.reach", statement=s, agree=None, detail="one side has no walking routes")
    off = [f"{w.room}: ours {'reach' if w.ours else 'miss'}, Pascal's {'reach' if w.pascal else 'miss'}"
           for w in both if w.ours != w.pascal]  # fmt: skip
    return Agreement(
        id="space.reach", statement=s, agree=not off, detail="; ".join(off[:5]), checked=len(both)
    )


def scene_of(
    plan: FloorPlan,
    flows: BuildingFlows | None,
    kinds: dict[str, dict[str, Any]],
    layout: LayoutPack,
    space: PackJson,
) -> list[dict[str, Any]]:
    return pascal.scene(
        plan,
        kinds,
        flows,
        beam_depth_mm=float(space.data.get("beams", {}).get("downstand_mm", 400)),
        stair_width_mm=layout["stair_clear_width"],
        stair_landing_mm=layout["stair_landing_depth"],
        stair_flights=int(layout["stair_flights"]),
        stair_targets={
            k: v for k, v in space.data.get("stair_targets", {}).items() if isinstance(v, int | float)
        },
    )


def spatial_model(
    plan: FloorPlan,
    kinds: dict[str, dict[str, Any]],
    layout: LayoutPack,
    space: PackJson,
    flows: BuildingFlows | None = None,
    plan_uri: str | None = None,
    engine: pascal.Pascal | None = None,
) -> SpatialModel:
    """The plan in three dimensions. ``engine``: the Pascal adapter (default: the shared one when it is
    available; pass None with ``pascal.available()`` false to run ours alone)."""
    spaces = our_spaces(plan)
    min_overlap = float(space.data.get("stacking", {}).get("min_overlap_m2", 0.5))
    stacks = our_stacks(plan, kinds, min_overlap)
    findings = stacking_findings(plan, stacks, space)
    nodes = scene_of(plan, flows, kinds, layout, space)
    a: dict[str, Any] | None = None
    if engine is None and pascal.available():
        engine = pascal.shared()
    if engine is not None:
        a = engine.call("analyse", nodes=nodes, settings={"min_overlap_m2": min_overlap})
        if a["errors"]:
            findings += [
                Finding(
                    source="pascal", code="SCENE_REFUSED", message=f"{e['id']}: {'; '.join(e['issues'][:3])}"
                )
                for e in a["errors"]
            ]
            a = None
    else:
        findings.append(
            Finding(
                source="edp",
                code="PASCAL_UNAVAILABLE",
                severity="info",
                message="Pascal's checks did not run (Node.js, or a build of pascal/, is missing): stairs, "
                "openings and headroom are not checked",
            )
        )
    stairs = _stairs(a, plan) if a else []
    if a:
        findings += _pascal_findings(a, stairs, space)
    ws = walks(plan, flows, a)
    return SpatialModel(
        plan_uri=plan_uri,
        engine=ENGINE if a else None,
        spaces=spaces,
        stacks=stacks,
        stairs=stairs,
        walks=ws,
        findings=findings,
        agreements=[_agree_heights(spaces, a), _agree_stacks(stacks, a), _agree_walks(ws)],
        scene=(a or {}).get("scene") or nodes,
        sources=[
            layout.locator("stair_clear_width", "stair_landing_depth", "stair_flights"),
            space.locator(),
        ],
    )


def summary(m: SpatialModel) -> dict[str, Any]:
    return {
        "engine": m.engine,
        "spaces": len(m.spaces),
        "stacks": len(m.stacks),
        "stairs": len(m.stairs),
        "findings": len(m.findings),
        "disagreements": sum(1 for g in m.agreements if g.agree is False),
    }
