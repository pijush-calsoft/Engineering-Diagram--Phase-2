"""AI proposes, the engine disposes (stage D7, OD-90).

A change to a designed floor plan is a list of **edits** to its brief, in a small fixed grammar, whoever
proposes it: the model, the engine's own rules (``engine_proposals``) or the person. The engine validates,
verifies and disposes of every proposal the same way (``dispose``), judging it on the whole design: every
measure of rules, slabs, load path, routes, build order, design intent, requirements and cross-checks, not
only the one thing it was made to fix. Everything here is deterministic: no model call, no randomness,
every list in a fixed order.

Edits::

    footprint.width:+0.5     footprint.depth:-1     footprint.width:=11
    levels:=2                entrance:=south
    room:Kitchen@0.area:=12  room:Kitchen@0.width:=3  room:Kitchen@0.depth:=4
    room:Kitchen@0.side:=north                         room:Kitchen@0.level:=1
    add:wc:WC 2@1:2.5        remove:Study@0

Brief keys the person can fix (``locked``): ``footprint``, ``footprint.width``, ``footprint.depth``,
``levels``, ``entrance``, ``rooms`` (none added or removed), ``room:<name>@<level>`` and
``room:<name>@<level>.<field>``.
"""

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from edp_contracts import SourceLocator
from edp_contracts.artifacts.design_intent import DesignIntent
from edp_contracts.artifacts.design_proposals import (
    Decision,
    Delta,
    DesignProposals,
    Disposition,
    Finding,
    Measure,
    Proposal,
    ProposalSource,
)
from edp_contracts.artifacts.floor_plan import FloorPlan, FootprintCut, PlanBrief, Point, RoomSpec
from edp_floorplan.layout import LayoutError, layout
from edp_floorplan.pack import PACK, LayoutPack, PackError, load_json, load_layout
from edp_floorplan.plangeom import corner_cuts, plan_outline, polygon_area
from edp_floorplan.verify import Run, analyse, verify

SIDES = ("north", "south", "east", "west")
FIELDS = ("area", "width", "depth", "side", "level")
STEP_M = 0.5  # footprint steps the engine tries
MAX_PROPOSALS = 40
LAYOUT_NOTES = (
    "TARGET_AREA_NOT_MET",
    "ROOM_SIZE_ADJUSTED",
    "UNASSIGNED_SPACE",
    "WINDOW_DROPPED",
    "ENTRANCE_INTO_ROOM",
    "ENTRANCE_SIDE_MOVED",
)

# What each measure means; the tier decides how a change to it is weighed.
MEASURES: list[tuple[str, str, str, str, str]] = [
    # key, label, unit, tier, better
    ("cross_checks_failed", "Results that disagree", "", "must", "lower"),
    ("must_not_met", "Must-requirements not met", "", "must", "lower"),
    ("intents_broken", "Intents broken", "", "must", "lower"),
    ("origin_broken", "Starting intents broken", "", "must", "lower"),
    ("rules_failed", "Rules failed", "", "should", "lower"),
    ("area_shortfall_m2", "Area short of the brief", "m²", "should", "lower"),
    ("layout_notes", "Layout changes to the brief", "", "should", "lower"),
    ("unassigned_m2", "Space with no room", "m²", "should", "lower"),
    ("should_not_met", "Should-requirements not met", "", "should", "lower"),
    ("private_passes", "Routes through private rooms", "", "should", "lower"),
    ("slab_margin_min", "Smallest slab margin", "", "should", "higher"),
    ("gross_m2", "Gross floor area", "m²", "cost", "lower"),
    ("build_days", "Build time", "days", "cost", "lower"),
    ("beams_columns", "Beams and columns needed", "", "cost", "lower"),
    ("foundation_kN", "Load on the foundations", "kN", "cost", "lower"),
    ("longest_route_m", "Longest walk from the entrance", "m", "cost", "lower"),
]
TIER_ORDER = {"must": 0, "should": 1, "cost": 2}

POLICY = [
    "R0 grounding: a model's proposal must cite at least one finding, rule, intent or requirement of this "
    "design, and nothing it cites may be made up, or it is rejected unread.",
    "R1 edits: every edit must be readable and name something in the brief, or the proposal is rejected.",
    "R2 fixed: a proposal that changes a value the person fixed is rejected.",
    "R3 layout: a brief the layout cannot lay out is rejected, with the layout's reasons.",
    "R4 cross-checks: a plan whose results disagree with one another is rejected.",
    "R5 requirements: a proposal that leaves a must-requirement not met that the current plan meets "
    "is rejected.",
    "R6 intent: a proposal that breaks what the current plan, or the project's first plan, means to keep, "
    "and was not asked for, is rejected.",
    "R7 no gain: a proposal that improves no measure is rejected.",
    "Otherwise a proposal worse on no measure is approved; one worse on some measure is referred to the "
    "person.",
    "Requested changes (the person's own, or the design chat's for the person's words) are held only to R1 "
    "to R4: the person asked for them, so their losses are referred, not rejected.",
]


class EditError(ValueError):
    pass


# --- edits --------------------------------------------------------------------------------------------

_ROOM = re.compile(
    r"^room:(?P<name>.+)@(?P<level>\d+)\.(?P<field>area|width|depth|side|level|through|door):=(?P<value>.+)$"
)
_ADD = re.compile(r"^add:(?P<type>[a-z]+):(?P<name>.+)@(?P<level>\d+):(?P<area>\d+(\.\d+)?)$")
_REMOVE = re.compile(r"^remove:(?P<name>.+)@(?P<level>\d+)$")
_FOOT = re.compile(r"^footprint\.(?P<axis>width|depth):(?P<op>[+-]|=)(?P<value>\d+(\.\d+)?)$")
_SET = re.compile(r"^(?P<what>levels|entrance):=(?P<value>.+)$")
# Stage D10: a corner of the footprint left out (width x depth, metres), or put back.
_CUT = re.compile(
    r"^cut:(?P<corner>north-east|north-west|south-east|south-west):="
    r"(?:(?P<w>\d+(\.\d+)?)x(?P<d>\d+(\.\d+)?)|(?P<none>none))$"
)


def room_key(name: str, level: int) -> str:
    return f"room:{name}@{level}"


def _find(brief: PlanBrief, name: str, level: int) -> RoomSpec:
    for r in brief.rooms:
        if r.name == name and r.level == level:
            return r
    raise EditError(f"there is no room {name} on level {level}")


def _num(value: str, what: str) -> float:
    try:
        v = float(value)
    except ValueError as exc:
        raise EditError(f"{what} must be a number, not {value!r}") from exc
    if not math.isfinite(v) or v <= 0:
        raise EditError(f"{what} must be more than 0")
    return round(v, 2)


def touches(edit: str) -> set[str]:
    """The brief keys an edit changes (for the person's fixed values)."""
    if m := _CUT.match(edit):
        return {"footprint", "footprint.shape"}
    if m := _FOOT.match(edit):
        return {"footprint", f"footprint.{m['axis']}"}
    if m := _SET.match(edit):
        return {m["what"]}
    if m := _ROOM.match(edit):
        k = room_key(m["name"], int(m["level"]))
        return {k, f"{k}.{m['field']}"}
    if m := _ADD.match(edit):
        return {"rooms", room_key(m["name"], int(m["level"]))}
    if m := _REMOVE.match(edit):
        k = room_key(m["name"], int(m["level"]))
        return {"rooms", k, f"{k}.exists"}
    return set()


def stated_keys(brief: PlanBrief) -> set[str]:
    """The brief keys the person gave: every value the brief does not list as an assumption. The design chat
    names each assumed value in plain words (e.g. "footprint 12 x 9 m chosen to fit the rooms", "Bedroom 2
    area 10 m2 (typical)"); a value whose key is named there was assumed, not stated."""
    text = " ".join(brief.assumptions).lower()
    keys: set[str] = set()
    if "footprint" not in text:
        keys |= {"footprint.width", "footprint.depth"}
        if brief.footprint_cuts:
            keys.add("footprint.shape")
    if not re.search(r"\blevels?\b|\bstorey|\bstories|\bfloors\b", text):
        keys.add("levels")
    if "entrance" not in text:
        keys.add("entrance")
    for r in brief.rooms:
        k = room_key(r.name, r.level)
        named = r.name.lower() in text
        keys.add(f"{k}.exists")
        if not named:
            keys.add(f"{k}.level")
            if r.area_m2 is not None:
                keys.add(f"{k}.area")
        # The chat sets widths, depths and sides only when the person gives them.
        for f in ("width", "depth"):
            if getattr(r, f"{f}_m") is not None:
                keys.add(f"{k}.{f}")
        if r.side != "any":
            keys.add(f"{k}.side")
        if r.through:
            keys.add(f"{k}.through")
        if r.door_at != "any":
            keys.add(f"{k}.door")
    return keys


def apply_edit(brief: PlanBrief, edit: str) -> PlanBrief:
    """The brief after one edit; ``EditError`` when the edit cannot be read or names nothing in the brief."""
    b = brief.model_copy(deep=True)
    if m := _CUT.match(edit):
        cuts = [c for c in b.footprint_cuts if c.corner != m["corner"]]
        if not m["none"]:
            w, d = _num(m["w"], "the width left out"), _num(m["d"], "the depth left out")
            if w >= b.footprint_width_m or d >= b.footprint_depth_m:
                raise EditError(f"the {m['corner']} corner left out would be as large as the footprint")
            cuts.append(FootprintCut(corner=m["corner"], width_m=w, depth_m=d))  # type: ignore[arg-type]
        if len(cuts) > 2:
            raise EditError("at most two corners can be left out")
        b.footprint_cuts = sorted(cuts, key=lambda c: c.corner)
    elif m := _FOOT.match(edit):
        attr = f"footprint_{m['axis']}_m"
        v = float(m["value"])
        new = {"+": getattr(b, attr) + v, "-": getattr(b, attr) - v, "=": v}[m["op"]]
        if new <= 0:
            raise EditError(f"the footprint {m['axis']} would be {new:g} m")
        setattr(b, attr, round(new, 2))
    elif m := _SET.match(edit):
        if m["what"] == "levels":
            n = int(_num(m["value"], "levels"))
            if not 1 <= n <= 4:
                raise EditError("levels must be 1 to 4")
            b.levels = n
        else:
            if m["value"] not in (*SIDES, "any"):
                raise EditError(f"the entrance side must be one of {', '.join(SIDES)}")
            b.entrance_side = m["value"]  # type: ignore[assignment]
    elif m := _ROOM.match(edit):
        r = _find(b, m["name"], int(m["level"]))
        f, val = m["field"], m["value"]
        if f == "side":
            if val not in (*SIDES, "any"):
                raise EditError(f"a side must be one of {', '.join(SIDES)} or any")
            r.side = val  # type: ignore[assignment]
        elif f == "through":
            if val == "none":
                r.through = None
            else:
                host = next((x for x in b.rooms if x.name == val and x.level == r.level), None)
                if host is None or host is r:
                    raise EditError(f"no other room {val} on level {r.level} to enter {r.name} through")
                r.through = val
        elif f == "door":
            if val not in ("middle", "end", "any"):
                raise EditError("a door is at the middle, an end, or any")
            r.door_at = val  # type: ignore[assignment]
        elif f == "level":
            lv = int(_num(val, "level")) if val != "0" else 0
            if lv >= b.levels:
                raise EditError(f"there is no level {lv}")
            r.level = lv
        else:
            setattr(r, f"{f}_m2" if f == "area" else f"{f}_m", _num(val, f))
    elif m := _ADD.match(edit):
        if any(r.name == m["name"] and r.level == int(m["level"]) for r in b.rooms):
            raise EditError(f"there is already a room {m['name']} on level {m['level']}")
        if int(m["level"]) >= b.levels:
            raise EditError(f"there is no level {m['level']}")
        try:
            spec = RoomSpec(
                name=m["name"], type=m["type"], level=int(m["level"]), area_m2=_num(m["area"], "area")
            )
        except ValueError as exc:
            raise EditError(f"cannot add {m['name']}: {exc}") from exc
        b.rooms.append(spec)
    elif m := _REMOVE.match(edit):
        r = _find(b, m["name"], int(m["level"]))
        if len(b.rooms) == 1:
            raise EditError("the last room cannot be removed")
        b.rooms.remove(r)
    else:
        raise EditError(f"not an edit this engine reads: {edit!r}")
    return PlanBrief.model_validate(b.model_dump())


def describe(edit: str) -> str:
    """An edit in plain words."""
    if m := _CUT.match(edit):
        if m["none"]:
            return f"the {m['corner']} corner of the footprint built on"
        return f"the {m['corner']} corner left out, {m['w']} x {m['d']} m"
    if m := _FOOT.match(edit):
        v = m["value"]
        return {
            "+": f"footprint {m['axis']} {v} m more",
            "-": f"footprint {m['axis']} {v} m less",
            "=": f"footprint {m['axis']} {v} m",
        }[m["op"]]
    if m := _SET.match(edit):
        return f"{m['what']} {m['value']}" if m["what"] == "levels" else f"entrance on the {m['value']} side"
    if m := _ROOM.match(edit):
        f, v, where = m["field"], m["value"], f"{m['name']} (level {m['level']})"
        return {
            "area": f"{where}: area {v} m²",
            "width": f"{where}: width {v} m",
            "depth": f"{where}: depth {v} m",
            "side": f"{where}: on the {v} side" if v != "any" else f"{where}: any side",
            "level": f"{where}: move to level {v}",
            "through": f"{where}: entered through {v}" if v != "none" else f"{where}: entered from the hall",
            "door": f"{where}: door at the {v}" if v != "any" else f"{where}: door where the layout puts it",
        }[f]
    if m := _ADD.match(edit):
        return f"add {m['name']} ({m['type']}, {m['area']} m²) on level {m['level']}"
    if m := _REMOVE.match(edit):
        return f"remove {m['name']} from level {m['level']}"
    return edit


def diff(before: PlanBrief, after: PlanBrief) -> list[str]:
    """The edits that turn one brief into another (a design-chat turn, as edits)."""
    out: list[str] = []
    for axis in ("width", "depth"):
        a, b = getattr(before, f"footprint_{axis}_m"), getattr(after, f"footprint_{axis}_m")
        if abs(a - b) > 1e-9:
            out.append(f"footprint.{axis}:={b:g}")
    if before.levels != after.levels:
        out.append(f"levels:={after.levels}")
    if before.entrance_side != after.entrance_side:
        out.append(f"entrance:={after.entrance_side}")
    cuts_a = {c.corner: (c.width_m, c.depth_m) for c in before.footprint_cuts}
    cuts_b = {c.corner: (c.width_m, c.depth_m) for c in after.footprint_cuts}
    for corner in sorted(set(cuts_a) | set(cuts_b)):
        if cuts_a.get(corner) != cuts_b.get(corner):
            wd = cuts_b.get(corner)
            out.append(f"cut:{corner}:=" + (f"{wd[0]:g}x{wd[1]:g}" if wd else "none"))
    old = {(r.name, r.level): r for r in before.rooms}
    new = {(r.name, r.level): r for r in after.rooms}
    for k in sorted(set(old) - set(new)):
        out.append(f"remove:{k[0]}@{k[1]}")
    for k in sorted(set(new) - set(old)):
        r = new[k]
        out.append(f"add:{r.type}:{r.name}@{r.level}:{(r.area_m2 or 0) or 1:g}")
        for f in ("width", "depth"):
            if getattr(r, f"{f}_m") is not None:
                out.append(f"room:{r.name}@{r.level}.{f}:={getattr(r, f'{f}_m'):g}")
        if r.side != "any":
            out.append(f"room:{r.name}@{r.level}.side:={r.side}")
        if r.through:
            out.append(f"room:{r.name}@{r.level}.through:={r.through}")
        if r.door_at != "any":
            out.append(f"room:{r.name}@{r.level}.door:={r.door_at}")
    for k in sorted(set(old) & set(new)):
        a, b = old[k], new[k]
        if a.through != b.through:
            out.append(f"room:{k[0]}@{k[1]}.through:={b.through or 'none'}")
        if a.door_at != b.door_at:
            out.append(f"room:{k[0]}@{k[1]}.door:={b.door_at}")
        for f, attr in (("area", "area_m2"), ("width", "width_m"), ("depth", "depth_m"), ("side", "side")):
            if getattr(a, attr) != getattr(b, attr) and getattr(b, attr) is not None:
                v = getattr(b, attr)
                out.append(
                    f"room:{k[0]}@{k[1]}.{f}:={v:g}"
                    if isinstance(v, float)
                    else f"room:{k[0]}@{k[1]}.{f}:={v}"
                )
    return out


def proposal(
    source: ProposalSource, edits: list[str], title: str = "", why: str = "", addresses: Iterable[str] = ()
) -> Proposal:
    return Proposal(
        id=" ; ".join(edits),
        source=source,
        title=title or "; ".join(describe(e) for e in edits),
        why=why,
        edits=list(edits),
        addresses=sorted(set(addresses)),
    )


# --- the whole design, measured -----------------------------------------------------------------------


SOURCE = SourceLocator(file_id="proposal", version="preview", handle="brief", confidence=1.0)


@dataclass
class Assessed:
    brief: PlanBrief  # for a plan read from a drawing or edited in 3D, the one it describes (stage D9)
    plan: FloorPlan
    flags: list[Any]
    run: Run
    values: dict[str, float | None]
    findings: list[Finding] = field(default_factory=list)
    unmet_must: set[str] = field(default_factory=set)
    parts: Counter = field(default_factory=Counter)  # component signatures, for the reach of a change
    broken: list[str] = field(default_factory=list)  # intents broken, current and starting


def _names(brief: PlanBrief) -> set[tuple[str, int]]:
    return {(r.name, r.level) for r in brief.rooms}


def plan_brief(plan: FloorPlan) -> PlanBrief:
    """The brief a plan describes, for a plan no brief laid out (read from a drawing or edited in 3D): its
    rooms by name, type and level, its footprint and storeys. Every value is the plan's, so none is
    assumed."""
    entrance = next((o for o in plan.openings if o.kind == "entrance"), None)
    side = "any"
    if entrance is not None:
        faces = _faces(plan, next(iter(entrance.connects), ""))
        side = sorted(faces)[0] if faces else "any"
    rooms = [
        RoomSpec(name=r.name, type=r.type, level=r.level, area_m2=r.area_m2 or None)
        for r in sorted(plan.rooms, key=lambda r: (r.level, r.id))
        if r.type != "other"
    ] or [RoomSpec(name=plan.rooms[0].name, type=plan.rooms[0].type, level=plan.rooms[0].level)]
    return PlanBrief(
        name=plan.name,
        footprint_width_m=plan.footprint[0] / 1000,
        footprint_depth_m=plan.footprint[1] / 1000,
        levels=max(1, min(4, len(plan.levels))),
        entrance_side=side if side != "any" else "west",
        footprint_cuts=[
            FootprintCut(corner=c, width_m=cw / 1000, depth_m=cd / 1000)  # type: ignore[arg-type]
            for c, cw, cd in corner_cuts(plan.footprint, plan.outline)
        ],
        rooms=rooms,
    )


def assess(
    brief: PlanBrief,
    pack: str = PACK,
    previous: DesignIntent | None = None,
    origin: DesignIntent | None = None,
) -> Assessed:
    """Lay the brief out and measure the whole design. ``previous`` is what the current plan means to keep,
    ``origin`` what the project's first plan meant to keep. Raises ``LayoutError`` when it cannot be laid
    out."""
    plan, flags = layout(brief, load_layout(pack), SOURCE)
    return measure(plan, list(flags), brief, pack, previous, origin)


def measure(
    plan: FloorPlan,
    flags: list[Any],
    brief: PlanBrief | None = None,
    pack: str = PACK,
    previous: DesignIntent | None = None,
    origin: DesignIntent | None = None,
) -> Assessed:
    """Measure the whole design of ``plan`` as it stands (laid out from ``brief``, read from a drawing, or
    edited in 3D): every D1 to D8 analysis, verification and the 16 measures."""
    lp = load_layout(pack)
    run = analyse(plan, pack, "preview://plan", brief, SOURCE, previous=previous)
    if brief is None:
        brief = plan_brief(plan)
    v = verify(run, load_json(pack, "requirements.json"))
    asked = _names(brief)
    assert run.flows and run.sequence and run.slabs and run.checks and run.intent
    tol = lp["target_area_tolerance"]
    shortfall = sum(
        max(0.0, r.target_area_m2 * (1 - tol) - r.area_m2) for r in plan.rooms if r.target_area_m2
    )
    unassigned = sum(r.area_m2 for r in plan.rooms if r.type == "other" and (r.name, r.level) not in asked)
    levels = {r.level for r in plan.rooms} or {0}
    origin_broken: list[str] = []
    if origin is not None:
        from edp_floorplan.intent import Context, compare

        ctx = Context(plan, run.graph, run.flows)
        origin_broken = [
            c.statement for c in compare(origin, run.intent.intents, ctx) if c.verdict == "broken"
        ]
    values: dict[str, float | None] = {
        "cross_checks_failed": sum(1 for c in v.cross_checks if c.passed is False),
        "must_not_met": sum(1 for r in v.requirements if r.level == "must" and r.verdict == "not_met"),
        "intents_broken": sum(1 for c in run.intent.changes if c.verdict == "broken"),
        "origin_broken": len(origin_broken),
        "rules_failed": sum(1 for r in run.checks.results if not r.passed),
        "area_shortfall_m2": round(shortfall, 2),
        "layout_notes": sum(1 for f in flags if f.code in LAYOUT_NOTES),
        "unassigned_m2": round(unassigned, 2),
        "should_not_met": sum(1 for r in v.requirements if r.level == "should" and r.verdict == "not_met"),
        "private_passes": sum(1 for r in run.flows.routes if r.through_private),
        "slab_margin_min": round(min((p.margin for p in run.slabs.panels), default=0.0), 2) or None,
        "gross_m2": round(polygon_area(plan_outline(plan.footprint, plan.outline)) / 1e6 * len(levels), 2),
        "build_days": round(run.sequence.total_days, 2),
        "beams_columns": sum(1 for m in run.flows.members if m.kind in ("beam", "column")),
        "foundation_kN": round(run.flows.balance.foundations_kN, 1),
        "longest_route_m": round(max((r.distance_m for r in run.flows.routes), default=0.0), 2),
    }
    a = Assessed(brief, plan, flags, run, values)
    a.unmet_must = {r.id for r in v.requirements if r.level == "must" and r.verdict == "not_met"}
    a.broken = [c.statement for c in run.intent.changes if c.verdict == "broken"] + [
        f"from the start: {s}" for s in origin_broken
    ]
    assert run.graph is not None
    a.parts = Counter(
        (c.kind, c.level, json.dumps(c.attributes, sort_keys=True, default=str))
        for c in run.graph.components
        if c.kind not in ("building", "outside")
    )
    a.findings = _findings(a, v)
    return a


def _room_of(plan: FloorPlan, element: str) -> tuple[str, int] | None:
    for r in plan.rooms:
        if r.id == element:
            return r.name, r.level
    return None


def _findings(a: Assessed, v) -> list[Finding]:  # noqa: ANN001
    out: list[Finding] = []
    assert a.run.checks and a.run.slabs and a.run.flows
    asked = _names(a.brief)
    for r in a.run.checks.results:
        if not r.passed:
            room = _room_of(a.plan, r.element)
            parts = [room_key(*room)] if room and room in asked else []
            if r.element.startswith("L") and r.element[1:].isdigit():
                parts.append(f"level:{r.element[1:]}")
            out.append(
                Finding(
                    code="RULE_FAILED", message=f"{r.title}: {r.message}", parts=[*parts, f"rule:{r.rule}"]
                )
            )
    tol = load_layout()["target_area_tolerance"]
    for rm in a.plan.rooms:
        if rm.target_area_m2 and rm.area_m2 < rm.target_area_m2 * (1 - tol) and (rm.name, rm.level) in asked:
            out.append(
                Finding(
                    code="TARGET_AREA_NOT_MET",
                    parts=[room_key(rm.name, rm.level)],
                    message=f"{rm.name}: {rm.area_m2:.1f} m², the brief asks for {rm.target_area_m2:g} m²",
                )
            )
        if rm.type == "other" and (rm.name, rm.level) not in asked:
            out.append(
                Finding(
                    code="UNASSIGNED_SPACE",
                    parts=[f"level:{rm.level}"],
                    message=f"{rm.area_m2:.1f} m² on level {rm.level} with no room",
                )
            )
    for f in a.flags:
        if f.code == "WINDOW_DROPPED":
            out.append(Finding(code="WINDOW_DROPPED", message=f.message))
    for p in a.run.slabs.panels:
        if p.margin < 1:
            out.append(
                Finding(
                    code="SLAB_OVER_LIMIT",
                    message=f"{p.room_name}: slab deflects {p.deflection_mm:.1f} mm, "
                    f"limit {p.limit_mm:.1f} mm",
                )
            )
    rooms = {r.id: r for r in a.plan.rooms}
    assert a.run.graph is not None
    bounds: dict[str, list[str]] = {}
    for lk in a.run.graph.links:
        if lk.relation == "bounds" and lk.target in rooms:
            bounds.setdefault(lk.source, []).append(lk.target)
    for m in a.run.flows.members:
        if m.kind in ("beam", "column"):
            # The wall the member carries, and, through the component graph, the rooms that wall bounds.
            held = sorted(
                {
                    room_key(rooms[r].name, rooms[r].level)
                    for r in bounds.get(m.host or "", [])
                    if (rooms[r].name, rooms[r].level) in asked
                }
            )
            out.append(Finding(code="WALL_NOT_ON_WALL", message=f"{m.name}: {m.reason}", parts=held))
    for rt in a.run.flows.routes:
        if rt.through_private:
            out.append(
                Finding(
                    code="ROUTE_THROUGH_PRIVATE",
                    message=f"the way to {rt.room} passes {', '.join(rt.through_private)}",
                )
            )
    for r in v.requirements:
        if r.verdict == "not_met":
            out.append(Finding(code="REQUIREMENT_NOT_MET", message=f"{r.id} {r.statement}"))
    for c in v.cross_checks:
        if c.passed is False:
            out.append(Finding(code="CROSS_CHECK_FAILED", message=f"{c.statement}: {c.detail}"))
    return out


# --- the engine's own proposals -----------------------------------------------------------------------


def engine_proposals(a: Assessed, pack: str = PACK) -> list[Proposal]:
    """Proposals made by rule from the findings, and a few explorations of the footprint and entrance. The
    engine does not judge them here: each is disposed of like any other."""
    b, plan = a.brief, a.plan
    rules = load_json(pack, "rules.json").data["rules"]
    min_area, min_width = rules.get("min_area_m2", {}), rules.get("min_width_m", {})
    lp = load_layout(pack)
    defaults = lp.default_area_m2
    tol = lp["target_area_tolerance"]
    by_key = {(r.name, r.level): r for r in plan.rooms}
    out: dict[str, Proposal] = {}

    def add(edits: list[str], why: str, codes: Iterable[str]) -> None:
        p = proposal("engine", edits, why=why, addresses=codes)
        if p.id not in out:
            out[p.id] = p

    grow = [f"footprint.{ax}:+{s:g}" for s in (STEP_M, 2 * STEP_M) for ax in ("width", "depth")]
    for spec in b.rooms:
        got = by_key.get((spec.name, spec.level))
        if got is None:
            continue
        key = f"room:{spec.name}@{spec.level}"
        if spec.type in min_area and got.area_m2 < min_area[spec.type]:
            need = math.ceil(min_area[spec.type] / (1 - tol) * 2) / 2
            add(
                [f"{key}.area:={need:g}"],
                f"{spec.name} is below the least area for a {spec.type}",
                ["RULE_FAILED"],
            )
            for e in grow:
                add([e], f"more room for {spec.name}", ["RULE_FAILED"])
        width = min(got_w for got_w in _room_dims(got))
        if spec.type in min_width and width < min_width[spec.type] - 1e-6:
            add(
                [f"{key}.width:={math.ceil(min_width[spec.type] * 10) / 10:g}"],
                f"{spec.name} is narrower than a {spec.type} may be",
                ["RULE_FAILED"],
            )
        if spec.area_m2 and got.area_m2 < spec.area_m2 * (1 - tol):
            for e in grow:
                add([e], f"{spec.name} is short of the area asked for", ["TARGET_AREA_NOT_MET"])
            reached = math.floor(got.area_m2 / (1 - tol) * 2) / 2
            if reached > 0 and reached < spec.area_m2:
                add(
                    [f"{key}.area:={reached:g}"],
                    f"ask for the {spec.name} area the plan can give",
                    ["TARGET_AREA_NOT_MET"],
                )
            for lv in range(b.levels):
                if lv != spec.level:
                    add(
                        [f"{key}.level:={lv}"],
                        f"{spec.name} may fit better on level {lv}",
                        ["TARGET_AREA_NOT_MET"],
                    )
    for f in a.findings:
        if f.code == "UNASSIGNED_SPACE":
            for ax in ("width", "depth"):
                add(
                    [f"footprint.{ax}:-{STEP_M:g}"],
                    "a smaller footprint leaves less space with no room",
                    ["UNASSIGNED_SPACE"],
                )
            lv = int(f.parts[0].split(":")[1]) if f.parts else 0
            biggest = max(
                (r for r in b.rooms if r.level == lv and r.type != "stair"),
                key=lambda r: (r.area_m2 or defaults.get(r.type, 0), r.name),
                default=None,
            )
            if biggest is not None:
                spare = next((r.area_m2 for r in plan.rooms if r.type == "other" and r.level == lv), 0.0)
                now = biggest.area_m2 or defaults.get(biggest.type, 10.0)
                add(
                    [f"room:{biggest.name}@{lv}.area:={math.floor((now + spare) * 2) / 2:g}"],
                    f"give the space with no room to {biggest.name}",
                    ["UNASSIGNED_SPACE"],
                )
        dark = f.code == "WINDOW_DROPPED" or any(x.startswith("rule:min_window_to_floor") for x in f.parts)
        if dark:
            for spec in b.rooms:
                if room_key(spec.name, spec.level) in f.parts or spec.name in f.message:
                    for side in SIDES:
                        if side != spec.side:
                            add(
                                [f"room:{spec.name}@{spec.level}.side:={side}"],
                                f"{spec.name} on an outside wall for daylight",
                                [f.code],
                            )
        if f.code == "WALL_NOT_ON_WALL":
            # Move a room the unsupported wall bounds, so the wall lands where a wall stands below.
            for part in f.parts:
                name, at = part[len("room:") :].rsplit("@", 1)
                held = next((r for r in b.rooms if r.name == name and r.level == int(at)), None)
                if held is None:
                    continue
                for side in SIDES:
                    if side != held.side:
                        add([f"{part}.side:={side}"], f"{name}'s wall would stand on a wall below", [f.code])
                if held.side != "any":
                    add([f"{part}.side:=any"], f"let the layout place {name} over the walls below", [f.code])
        if f.code == "SLAB_OVER_LIMIT":
            add([f"footprint.depth:-{STEP_M:g}"], "shorter spans bend less", ["SLAB_OVER_LIMIT"])
        if "rule:access.wet_room" in f.parts:
            wet = next((int(x.split(":")[1]) for x in f.parts if x.startswith("level:")), None)
            if wet is not None:
                add(
                    [f"add:wc:WC {wet + 1}@{wet}:{max(min_area.get('wc', 1.2), defaults.get('wc', 2.0)):g}"],
                    f"a WC on level {wet}",
                    ["RULE_FAILED"],
                )
    # Explorations: every design gets these, so the person sees what the footprint and entrance trade.
    for ax in ("width", "depth"):
        add([f"footprint.{ax}:+{STEP_M:g}"], "explore a larger footprint", [])
        add([f"footprint.{ax}:-{STEP_M:g}"], "explore a smaller footprint", [])
    for side in SIDES:
        if side != b.entrance_side:
            add([f"entrance:={side}"], f"explore the entrance on the {side} side", [])
    return [out[k] for k in sorted(out)][:MAX_PROPOSALS]


def _room_dims(r) -> tuple[float, float]:  # noqa: ANN001
    xs = [p[0] for p in r.polygon]
    ys = [p[1] for p in r.polygon]
    return ((max(xs) - min(xs)) / 1000, (max(ys) - min(ys)) / 1000)


# --- disposal -----------------------------------------------------------------------------------------


def _effect(tier_better: str, before: float | None, after: float | None) -> str:
    if before is None or after is None or abs(before - after) < 0.005:
        return "same"
    up = after > before
    return "better" if (up and tier_better == "higher") or (not up and tier_better == "lower") else "worse"


def _deltas(before: dict[str, float | None], after: dict[str, float | None]) -> list[Delta]:
    return [
        Delta(
            key=k,
            label=label,
            unit=unit,
            tier=tier,
            before=before[k],
            after=after[k],  # type: ignore[arg-type]
            effect=_effect(better, before[k], after[k]),
        )  # type: ignore[arg-type]
        for k, label, unit, tier, better in MEASURES
    ]


def _say(d: Delta) -> str:
    def n(x: float | None) -> str:
        return "-" if x is None else f"{x:g}"

    unit = f" {d.unit}" if d.unit else ""
    return f"{d.label}: {n(d.before)} to {n(d.after)}{unit}"


def brief_key(brief: PlanBrief) -> str:
    return hashlib.sha256(brief.model_dump_json(exclude={"assumptions"}).encode()).hexdigest()


def assess_cached(
    brief: PlanBrief,
    pack: str,
    previous: DesignIntent | None,
    origin: DesignIntent | None,
    cache: dict[str, Assessed] | None,
) -> Assessed:
    if cache is None:
        return assess(brief, pack, previous, origin)
    key = brief_key(brief)
    if key not in cache:
        cache[key] = assess(brief, pack, previous, origin)
    return cache[key]


def references(a: Assessed) -> set[str]:
    """What a proposal can cite on this design: finding codes, rule ids and families, intent and requirement
    ids. A model's proposal that cites anything else is ungrounded (R0)."""
    refs = {f.code for f in a.findings}
    assert a.run.checks is not None and a.run.intent is not None
    for r in a.run.checks.results:
        refs |= {r.rule, r.rule.split(".")[0]}
    refs |= {i.id for i in a.run.intent.intents}
    refs |= {r["id"] for r in load_json(PACK, "requirements.json").data.get("requirements", [])}
    return refs


def dispose(
    p: Proposal,
    base: Assessed,
    locked: Iterable[str] = (),
    previous: DesignIntent | None = None,
    pack: str = PACK,
    requested: bool = False,
    origin: DesignIntent | None = None,
    cache: dict[str, Assessed] | None = None,
    stated: Iterable[str] = (),
) -> Disposition:
    """Validate, verify and dispose of one proposal against the current design ``base``. ``cache`` keeps
    measured plans by brief, so a plan reached twice (two proposals, or a search) is measured once."""
    out = Disposition(proposal=p, decision="rejected", changes=[describe(e) for e in p.edits])
    if p.source == "model" and not requested:
        known = references(base)
        made_up = [c for c in p.cites if c not in known]
        if not p.cites or made_up:
            out.rule = "R0 grounding"
            out.reasons = [
                f"cites what this design does not have: {', '.join(made_up)}"
                if made_up
                else "cites no finding, rule, intent or requirement of this design"
            ]
            return out
    if not p.edits:
        out.reasons, out.rule = ["no edits"], "R1 edits"
        return out
    brief = base.brief
    for e in p.edits:
        try:
            brief = apply_edit(brief, e)
        except EditError as exc:
            out.reasons, out.rule = [f"{e}: {exc}"], "R1 edits"
            return out
    hit = sorted(k for e in p.edits for k in touches(e) if k in set(locked))
    if hit:
        out.reasons, out.rule = [f"changes what you fixed: {', '.join(dict.fromkeys(hit))}"], "R2 fixed"
        return out
    out.brief = json.loads(brief.model_dump_json())
    try:
        after = assess_cached(brief, pack, previous, origin, cache)
    except LayoutError as exc:
        out.reasons, out.rule = list(exc.reasons), "R3 layout"
        return out
    except PackError as exc:
        out.reasons, out.rule = [str(exc)], "R3 layout"
        return out
    out.validated = out.verified = True
    said = set(stated)
    out.stated_changed = sorted(
        {describe(e) for e in p.edits if not requested and any(k in said for k in touches(e))}
    )
    changed = after.parts - base.parts
    out.reach = dict(sorted(Counter(k[0] for k in changed.elements()).items()))
    out.deltas = _deltas(base.values, after.values)
    out.gains = [_say(d) for d in out.deltas if d.effect == "better"]
    out.costs = [_say(d) for d in out.deltas if d.effect == "worse"]
    decision: Decision
    if after.values["cross_checks_failed"]:
        decision, out.rule = "rejected", "R4 cross-checks"
        out.reasons = [f.message for f in after.findings if f.code == "CROSS_CHECK_FAILED"]
    elif not requested and (lost := sorted(after.unmet_must - base.unmet_must)):
        decision, out.rule = "rejected", "R5 requirements"
        out.reasons = [f"leaves {', '.join(lost)} not met"]
    elif not requested and any(
        (after.values[k] or 0) > (base.values[k] or 0) for k in ("intents_broken", "origin_broken")
    ):
        decision, out.rule = "rejected", "R6 intent"
        out.reasons = [f"breaks: {s}" for s in after.broken][:5]
    elif not requested and not out.gains:
        decision, out.rule = "rejected", "R7 no gain"
        out.reasons = ["better on no measure"]
    elif out.stated_changed:
        # What the person asked for at the start is theirs to change: never approved, only put to them.
        decision, out.rule = "referred", None
        out.reasons = ["changes what you asked for at the start: " + "; ".join(out.stated_changed)]
        if out.costs:
            out.reasons.append(
                "and is worse on " + ", ".join(d.label.lower() for d in out.deltas if d.effect == "worse")
            )
    elif not out.costs:
        decision, out.rule = "approved", None
        out.reasons = (
            [
                "better on "
                + ", ".join(d.label.lower() for d in out.deltas if d.effect == "better")
                + "; worse on nothing"
            ]
            if out.gains
            else ["changes no measure"]
        )
    else:
        decision, out.rule = "referred", None
        out.reasons = [
            "a trade for you to weigh: worse on "
            + ", ".join(d.label.lower() for d in out.deltas if d.effect == "worse")
        ]
        if requested and after.broken:
            out.reasons += [f"breaks: {s}" for s in after.broken][:5]
    out.decision = decision
    return out


def _rank_key(d: Disposition) -> tuple:
    by = {x.key: x for x in d.deltas}
    worse = [TIER_ORDER[x.tier] for x in d.deltas if x.effect == "worse"]
    better = [TIER_ORDER[x.tier] for x in d.deltas if x.effect == "better"]
    return (
        {"approved": 0, "referred": 1, "rejected": 2}[d.decision],
        len(d.stated_changed),  # a proposal that keeps to what the person asked for comes first
        min(worse, default=9) * -1,  # a cost to a must or should measure sorts after a cost to cost only
        -sum(1 for t in better if t < 2),  # most better on must and should
        len(worse),
        -len(better),
        ((by["gross_m2"].after or 0) - (by["gross_m2"].before or 0)) if "gross_m2" in by else 0.0,
        d.proposal.id,
    )


def _dominates(a: Disposition, b: Disposition) -> bool:
    """``a`` is as good as ``b`` on every measure and better on one."""
    va = {x.key: x.after for x in a.deltas}
    vb = {x.key: x.after for x in b.deltas}
    strict = False
    for k, _label, _unit, _tier, better in MEASURES:
        x, y = va.get(k), vb.get(k)
        if x is None or y is None:
            continue
        if abs(x - y) < 0.005:
            continue
        if (x < y) == (better == "lower"):
            strict = True
        else:
            return False
    return strict


def propose_and_dispose(
    run_id: str,
    brief: PlanBrief,
    pack: str = PACK,
    previous: DesignIntent | None = None,
    locked: Iterable[str] = (),
    set_aside: Iterable[str] = (),
    chosen: Iterable[str] = (),
    proposals: Iterable[Proposal] = (),
    engine: bool = True,
    origin: DesignIntent | None = None,
    depth: int = 2,
    stated: Iterable[str] = (),
    model: Callable[[str], list[Proposal]] | None = None,
    origin_request: str | None = None,
) -> DesignProposals:
    """The engine's proposals and any given (the model's, the person's), each disposed of, against the
    current design with the person's chosen edits applied. Deterministic for the same inputs."""
    locked, set_aside, chosen = sorted(set(locked)), sorted(set(set_aside)), list(chosen)
    stated = sorted(set(stated))
    cache: dict[str, Assessed] = {}
    current = assess(brief, pack, origin=origin)
    base, chosen_d = current, None
    if chosen:
        chosen_d = dispose(
            proposal("person", chosen, why="the changes you have taken so far"),
            current,
            locked,
            previous,
            pack,
            requested=True,
            origin=origin,
            cache=cache,
        )
        if chosen_d.validated and chosen_d.brief is not None:
            base = assess(PlanBrief.model_validate(chosen_d.brief), pack, previous, origin)
    given = list(proposals)
    candidates = (engine_proposals(base, pack) if engine else []) + given
    seen: dict[str, Proposal] = {}
    for p in candidates:  # the same edits from two sources are one proposal; the first source named stays
        seen.setdefault(p.id, p)
    dispositions = []
    for pid in sorted(seen, key=lambda k: (seen[k].source != "person", seen[k].source != "model", k)):
        p = seen[pid]
        if pid in set_aside:
            continue
        d = dispose(
            p,
            base,
            locked,
            previous,
            pack,
            requested=p.source == "person",
            origin=origin,
            cache=cache,
            stated=stated,
        )
        dispositions.append(d)
    kept = [d for d in dispositions if d.decision != "rejected"]
    for d in kept:
        for other in kept:
            if other is not d and _dominates(other, d):
                d.dominated_by = min(o.proposal.id for o in kept if o is not d and _dominates(o, d))
                break
    dispositions.sort(key=_rank_key)
    foresight = None
    if depth >= 2:
        from edp_floorplan.foresight import foresee

        # Look ahead from every proposal that could be laid out: a step that alone is no better may lead
        # somewhere that is.
        moves = [d.proposal for d in dispositions if d.validated]
        foresight = foresee(
            base, moves, locked, previous, origin, pack, depth=depth, cache=cache, stated=stated
        )
    for i, d in enumerate([d for d in dispositions if d.decision != "rejected"], 1):
        d.rank = i
    lp: LayoutPack = load_layout(pack)
    result = DesignProposals(
        run_id=run_id,
        brief_sha256=hashlib.sha256(brief.model_dump_json().encode()).hexdigest(),
        pack=pack,
        locked=locked,
        set_aside=set_aside,
        chosen=chosen,
        measures=[
            Measure(key=k, label=label, unit=unit, tier=tier, better=better, value=base.values[k])  # type: ignore[arg-type]
            for k, label, unit, tier, better in MEASURES
        ],
        findings=base.findings,
        chosen_disposition=chosen_d,
        dispositions=dispositions,
        foresight=foresight,
        policy=POLICY,
        sources=[load_json(pack, "rules.json").locator(), load_json(pack, "requirements.json").locator()],
    )
    del lp
    if model is not None:
        # The model proposes last, from everything the engine found and tried; its proposals are disposed of
        # like the engine's, and must cite what they stand on (R0).
        asked = {d.proposal.id for d in result.dispositions}
        for p in model(grounding(base, result, origin_request, stated)):
            if p.id in asked or p.id in set_aside:
                continue
            asked.add(p.id)
            result.dispositions.append(
                dispose(p, base, locked, previous, pack, origin=origin, cache=cache, stated=stated)
            )
        result.dispositions.sort(key=_rank_key)
        for i, d in enumerate([d for d in result.dispositions if d.decision != "rejected"], 1):
            d.rank = i
    body = result.model_dump_json(exclude={"digest"})
    result.digest = hashlib.sha256(body.encode()).hexdigest()
    return result


def settled(brief: PlanBrief, edits: Iterable[str]) -> PlanBrief:
    """``brief`` without the assumptions about what the person has now decided: a value they accepted an edit
    to is theirs, no longer the design chat's assumption."""
    words: list[str] = []
    for e in edits:
        for k in touches(e):
            if k.startswith("footprint"):
                words.append("footprint")
            elif k in ("levels", "entrance"):
                words.append("storey" if k == "levels" else k)
            elif k.startswith("room:"):
                words.append(k[len("room:") :].rsplit("@", 1)[0].lower())
    kept = [a for a in brief.assumptions if not any(w in a.lower() for w in words)]
    return brief.model_copy(update={"assumptions": kept})


def accept(brief: PlanBrief, edits: list[str], locked: Iterable[str] = ()) -> PlanBrief:
    """The brief after the person's accepted edits, validated (R1 to R3); ``EditError`` or ``LayoutError``
    when it cannot be made."""
    for e in edits:
        brief = apply_edit(brief, e)
    hit = sorted({k for e in edits for k in touches(e)} & set(locked))
    if hit:
        raise EditError(f"changes what you fixed: {', '.join(hit)}")
    layout(brief, load_layout(), SOURCE)
    return settled(brief, edits)


# --- grounding for the model --------------------------------------------------------------------------

GRAMMAR = """Edits (one string each, exactly as shown):
  footprint.width:+0.5 | footprint.width:-0.5 | footprint.width:=11   (also footprint.depth; metres)
  levels:=2 | entrance:=north|south|east|west
  room:<name>@<level>.area:=<m2> | .width:=<m> | .depth:=<m> | .side:=north|south|east|west|any | .level:=<n>
  add:<type>:<name>@<level>:<area m2> | remove:<name>@<level>"""


def grounding(
    a: Assessed,
    result: DesignProposals,
    origin_request: str | None = None,
    stated: Iterable[str] = (),
) -> str:
    """Everything the model is given to propose from, as one deterministic block of data: what the person
    asked for at the start, the current brief, what is fixed, the engine's findings and measures, the rule
    base with its reasons, the component graph's rooms with what they adjoin and connect to, the load path's
    beams and columns, the engine's own decision tree, and the ids a proposal may cite."""
    assert a.run.graph is not None and a.run.flows is not None and a.run.knowledge is not None
    rooms = {r.id: r for r in a.plan.rooms}
    near: dict[str, set[str]] = {}
    for lk in a.run.graph.links:
        if lk.relation in ("adjoins", "connects") and lk.source in rooms and lk.target in rooms:
            near.setdefault(lk.source, set()).add(rooms[lk.target].name)
            near.setdefault(lk.target, set()).add(rooms[lk.source].name)
    data: dict[str, Any] = {
        "asked_at_start": {"request": origin_request, "stated_values": sorted(set(stated))},
        "brief": json.loads(a.brief.model_dump_json(exclude={"schema_version"})),
        "fixed_by_the_person": result.locked,
        "set_aside_by_the_person": result.set_aside,
        "measures": {m.key: m.value for m in result.measures},
        "findings": [f.model_dump() for f in result.findings],
        "rules": [
            {"id": k.id, "title": k.title, "value": k.value, "unit": k.unit, "why": k.why}
            for k in a.run.knowledge.rules
        ],
        "rooms": [
            {
                "name": r.name, "level": r.level, "type": r.type, "area_m2": round(r.area_m2, 1),
                "asked_m2": r.target_area_m2, "next_to": sorted(near.get(r.id, set())),
            }
            for r in sorted(a.plan.rooms, key=lambda r: (r.level, r.name))
        ],
        "load_path": [
            {"member": m.name, "kind": m.kind, "why": m.reason}
            for m in a.run.flows.members
            if m.kind in ("beam", "column")
        ],
        "engine_tree": {
            "single_edits": [
                {"edits": d.proposal.edits, "decision": d.decision, "rule": d.rule, "gains": d.gains,
                 "costs": d.costs, "why": d.reasons[:1]}
                for d in result.dispositions
            ],
            "paths": [
                {"edits": p.edits, "decision": p.disposition.decision, "gains": p.disposition.gains}
                for p in (result.foresight.paths if result.foresight else [])
            ],
        },
        "you_may_cite": sorted(references(a)),
    }  # fmt: skip
    return json.dumps(data, sort_keys=True, default=str)


# --- stage D9 (OD-92): a plan edited in 3D, disposed of as the person's own change ----------------------


def _bbox_mm(poly: list[Point]) -> tuple[float, float]:
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return max(xs) - min(xs), max(ys) - min(ys)


def _faces(plan: FloorPlan, room_id: str) -> set[str]:
    """The sides of the building a room's outside walls face."""
    xs = [p[0] for w in plan.walls if w.exterior for p in (w.start, w.end)]
    ys = [p[1] for w in plan.walls if w.exterior for p in (w.start, w.end)]
    if not xs:
        return set()
    out: set[str] = set()
    for w in plan.walls:
        if not (w.exterior and room_id in w.spaces):
            continue
        if w.start[1] == w.end[1]:
            out.add("north" if abs(w.start[1] - max(ys)) < abs(w.start[1] - min(ys)) else "south")
        elif w.start[0] == w.end[0]:
            out.add("east" if abs(w.start[0] - max(xs)) < abs(w.start[0] - min(xs)) else "west")
    return out


def scene_changes(before: FloorPlan, after: FloorPlan) -> list[tuple[str, str, set[str]]]:
    """What an edit in 3D changed, element by element: (edit, in plain words, the brief keys it touches)."""
    out: list[tuple[str, str, set[str]]] = []
    rb, ra = {r.id: r for r in before.rooms}, {r.id: r for r in after.rooms}
    for rid in sorted(set(rb) | set(ra)):
        a, b = rb.get(rid), ra.get(rid)
        if a is None and b is not None:
            out.append((f"scene:{rid}:added", f"adds {b.name} ({b.type}, {b.area_m2:g} m², level {b.level})",
                        {"rooms", room_key(b.name, b.level)}))  # fmt: skip
            continue
        if b is None and a is not None:
            k = room_key(a.name, a.level)
            out.append((f"scene:{rid}:removed", f"removes {a.name}", {"rooms", k, f"{k}.exists"}))
            continue
        assert a is not None and b is not None
        k = room_key(a.name, a.level)
        if b.name != a.name or b.type != a.type:
            out.append((f"scene:{rid}:renamed", f"{a.name} ({a.type}) becomes {b.name} ({b.type})", {k}))
        if abs(b.area_m2 - a.area_m2) > max(0.05, 0.01 * a.area_m2):
            out.append((f"scene:{rid}:area", f"{a.name} {a.area_m2:g} to {b.area_m2:g} m²", {k, f"{k}.area"}))
        (wa, da), (wb, db) = _bbox_mm(a.polygon), _bbox_mm(b.polygon)
        for f, x, y in (("width", wa, wb), ("depth", da, db)):
            if abs(x - y) > 10:
                out.append(
                    (f"scene:{rid}:{f}", f"{a.name} {f} {x / 1000:g} to {y / 1000:g} m", {k, f"{k}.{f}"})
                )
        fa, fb = _faces(before, rid), _faces(after, rid)
        if fa != fb:
            said = ", ".join(sorted(fb)) or "no outside wall"
            out.append((f"scene:{rid}:side", f"{a.name} now faces {said}", {k, f"{k}.side"}))
    wb_, wa_ = {w.id: w for w in before.walls}, {w.id: w for w in after.walls}
    for wid in sorted(set(wb_) | set(wa_)):
        a_w, b_w = wb_.get(wid), wa_.get(wid)
        if a_w is None:
            out.append((f"scene:{wid}:added", f"adds wall {wid}", set()))
        elif b_w is None:
            out.append((f"scene:{wid}:removed", f"removes wall {wid}", set()))
        elif (math.dist(a_w.start, b_w.start) > 5 or math.dist(a_w.end, b_w.end) > 5
              or abs(a_w.thickness - b_w.thickness) > 1):  # fmt: skip
            out.append((f"scene:{wid}:moved", f"moves or resizes wall {wid}", set()))
    ob, oa = {o.id: o for o in before.openings}, {o.id: o for o in after.openings}
    for oid in sorted(set(ob) | set(oa)):
        a_o, b_o = ob.get(oid), oa.get(oid)
        keys = {"entrance"} if "entrance" in {getattr(a_o, "kind", ""), getattr(b_o, "kind", "")} else set()
        if a_o is None:
            assert b_o is not None
            out.append((f"scene:{oid}:added", f"adds a {b_o.kind} on {b_o.wall}", keys))
        elif b_o is None:
            out.append((f"scene:{oid}:removed", f"removes {a_o.kind} {oid}", keys))
        elif (b_o.wall != a_o.wall or abs(b_o.offset - a_o.offset) > 10 or abs(b_o.width - a_o.width) > 1
              or abs(b_o.height - a_o.height) > 1 or abs(b_o.sill - a_o.sill) > 1):  # fmt: skip
            out.append((f"scene:{oid}:moved", f"moves or resizes {a_o.kind} {oid}", keys))
    for axis, i in (("width", 0), ("depth", 1)):
        if abs(after.footprint[i] - before.footprint[i]) > 10:
            out.append((f"scene:footprint.{axis}", f"footprint {axis} {before.footprint[i] / 1000:g} to "
                        f"{after.footprint[i] / 1000:g} m", {"footprint", f"footprint.{axis}"}))  # fmt: skip
    shape_a = corner_cuts(before.footprint, before.outline)
    shape_b = corner_cuts(after.footprint, after.outline)
    area_a = polygon_area(plan_outline(before.footprint, before.outline))
    area_b = polygon_area(plan_outline(after.footprint, after.outline))
    if shape_a != shape_b or abs(area_a - area_b) > 1e4:
        out.append(("scene:footprint.shape", f"outline {area_a / 1e6:.1f} to {area_b / 1e6:.1f} m² "
                    f"({len(shape_b)} corner(s) left out)", {"footprint", "footprint.shape"}))  # fmt: skip
    if len(after.levels) != len(before.levels):
        out.append(("scene:levels", f"{len(before.levels)} to {len(after.levels)} storeys", {"levels"}))
    for lb, la in zip(before.levels, after.levels, strict=False):
        if abs(lb.height - la.height) > 1:
            said = f"{la.name} storey height {lb.height:g} to {la.height:g} mm"
            out.append((f"scene:L{la.index}:height", said, set()))
    return out


def dispose_plan(
    after_plan: FloorPlan,
    after_flags: list[Any],
    base: Assessed,
    pack: str = PACK,
    previous: DesignIntent | None = None,
    origin: DesignIntent | None = None,
    locked: Iterable[str] = (),
    stated: Iterable[str] = (),
    title: str = "",
) -> tuple[Disposition, Assessed | None]:
    """Validate, verify and dispose of a plan the person edited in 3D, against the current design ``base``.
    The person's own change (as D7's accept): held to R1 (something changed), R2 (nothing they fixed), R3 (the
    plan can be analysed) and R4 (the cross-checks agree); otherwise approved when worse on nothing, else
    referred with what it costs, the intents it breaks and the values stated at the start it changes."""
    changes = scene_changes(base.plan, after_plan)
    p = Proposal(id=" ; ".join(c[0] for c in changes) or "scene:none", source="person",
                 title=title or "Edited in 3D", edits=[c[0] for c in changes])  # fmt: skip
    out = Disposition(proposal=p, decision="rejected", changes=[c[1] for c in changes])
    if not changes:
        out.reasons, out.rule = ["the 3D model changes nothing in the plan"], "R1 edits"
        return out, None
    touched = {k for c in changes for k in c[2]}
    hit = sorted(touched & set(locked))
    if hit:
        out.reasons, out.rule = [f"changes what you fixed: {', '.join(hit)}"], "R2 fixed"
        return out, None
    try:
        after = measure(after_plan, after_flags, None, pack, previous, origin)
    except (PackError, ValueError, AssertionError) as exc:
        out.reasons, out.rule = [f"the edited plan cannot be analysed: {exc}"], "R3 layout"
        return out, None
    out.validated = out.verified = True
    out.stated_changed = sorted({c[1] for c in changes if c[2] & set(stated)})
    changed = after.parts - base.parts
    out.reach = dict(sorted(Counter(k[0] for k in changed.elements()).items()))
    out.deltas = _deltas(base.values, after.values)
    out.gains = [_say(d) for d in out.deltas if d.effect == "better"]
    out.costs = [_say(d) for d in out.deltas if d.effect == "worse"]
    if after.values["cross_checks_failed"]:
        out.rule = "R4 cross-checks"
        out.reasons = [f.message for f in after.findings if f.code == "CROSS_CHECK_FAILED"]
        return out, after
    reasons: list[str] = []
    if out.costs:
        reasons.append("a trade for you to weigh: worse on "
                       + ", ".join(d.label.lower() for d in out.deltas if d.effect == "worse"))  # fmt: skip
    if out.stated_changed:
        reasons.append("changes what you asked for at the start: " + "; ".join(out.stated_changed))
    # What the edit newly gets wrong, by name: the rules and requirements it fails that the plan passed.
    before = {(f.code, f.message) for f in base.findings}
    failing = ("RULE_FAILED", "REQUIREMENT_NOT_MET", "SLAB_OVER_LIMIT", "ROUTE_THROUGH_PRIVATE")
    new = [f.message for f in after.findings if f.code in failing and (f.code, f.message) not in before]
    reasons += [f"now fails: {m}" for m in new][:6]
    reasons += [f"breaks: {s}" for s in after.broken][:5]
    review = [f.message for f in after_flags if getattr(f, "severity", "info") != "info"]
    reasons += review[:5]
    if reasons:
        out.decision, out.reasons = "referred", reasons
    else:
        out.decision = "approved"
        out.reasons = (
            ["better on " + ", ".join(d.label.lower() for d in out.deltas if d.effect == "better")
             + "; worse on nothing"]
            if out.gains else ["changes no measure"]
        )  # fmt: skip
    return out, after
