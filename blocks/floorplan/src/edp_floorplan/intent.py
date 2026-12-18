"""Design intent (stage D4): why each part of a floor plan is as it is, kept as checks run on every change.

Intents come from three places:

- **the brief** (``requirement``): the footprint, the storeys, each room the person asked for with its area,
  fixed width or depth and the side it must face;
- **the pack's rules** (``rule``, ``rules.json``): minimum areas and widths, door widths, daylight;
- **the plan as it stands** (``function`` and ``structure``, from the stage D2 flows): every room reached
  from the entrance, rooms reached without passing through a bedroom or bathroom, stairs that rise to the
  storey above, upper walls standing on walls rather than beams, no columns needed, the load in balance.

Each intent's check names parts as a person would (a room's name and storey, the rooms a door joins, a wall's
line), so the intents of one run can be checked on the plan of the next. ``compare`` does that for a change.
See ``edp_contracts.artifacts.design_intent``.
"""

from collections import defaultdict
from collections.abc import Callable

from edp_contracts.artifacts.building_flows import BuildingFlows
from edp_contracts.artifacts.building_graph import BuildingGraph
from edp_contracts.artifacts.design_intent import (
    DesignIntent,
    Intent,
    IntentChange,
    IntentCheck,
    IntentKind,
    Origin,
    Status,
    Verdict,
)
from edp_contracts.artifacts.domain_knowledge import DomainKnowledge
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief, Room
from edp_contracts.block import SourceLocator
from edp_floorplan.knowledge import rule_for
from edp_floorplan.pack import PackJson

OUTSIDE = "outside"
NEAR = 50.0  # mm: how close a room must come to an outside wall's face, or a wall end to a line
DIM_TOL = 0.02  # a fixed width or depth holds within 2 %


def _dims(r: Room) -> tuple[float, float, float, float]:
    xs = [p[0] for p in r.polygon]
    ys = [p[1] for p in r.polygon]
    return min(xs), min(ys), max(xs), max(ys)


def _outline_faces(outline: list[tuple[float, float]], r: Room, t: float) -> set[str]:
    """The sides a room faces: each edge of the (counter-clockwise) outline it runs along, within ``t``."""
    out = set()
    for (ax, ay), (bx, by) in zip(outline, outline[1:] + outline[:1], strict=True):
        horizontal = abs(ay - by) < 0.5
        side = ("south" if bx > ax else "north") if horizontal else ("east" if by > ay else "west")
        lo, hi = sorted((ax, bx)) if horizontal else sorted((ay, by))
        for (px, py), (qx, qy) in zip(r.polygon, r.polygon[1:] + r.polygon[:1], strict=True):
            if horizontal and abs(py - qy) < 0.5 and abs(py - ay) <= t:
                u, v = sorted((px, qx))
            elif not horizontal and abs(px - qx) < 0.5 and abs(px - ax) <= t:
                u, v = sorted((py, qy))
            else:
                continue
            if min(v, hi) - max(u, lo) > 1:
                out.add(side)
    return out


TYPE_WORDS = {"living": "living room", "wc": "WC", "hall": "hall", "stair": "stair", "other": "room"}


def _kind(room_type: str) -> str:
    """A room type as a person says it: "a living room", "an office"."""
    word = TYPE_WORDS.get(room_type, room_type.replace("_", " "))
    return f"{'an' if word[0] in 'aeiou' else 'a'} {word}"


def _place(name: str, level: int) -> str:
    return f"{name}@{level}"


class Context:
    """A plan with what its checks need: rooms by name and storey, routes, load path."""

    def __init__(self, plan: FloorPlan, graph: BuildingGraph | None, flows: BuildingFlows | None) -> None:
        self.plan, self.graph, self.flows = plan, graph, flows
        self.rooms: dict[str, Room] = {}
        for r in plan.rooms:
            self.rooms.setdefault(_place(r.name, r.level), r)
        self.by_id = {r.id: r for r in plan.rooms}
        self.level_names = {lv.index: lv.name for lv in plan.levels}

    def room(self, p: dict) -> Room | None:
        return self.rooms.get(_place(str(p.get("name")), int(p.get("level", 0))))

    def space_name(self, sid: str) -> str:
        r = self.by_id.get(sid)
        return _place(r.name, r.level) if r else OUTSIDE

    def wall_sides(self, w) -> list[str]:  # noqa: ANN001
        sides = {self.space_name(x) for x in w.spaces}
        if w.exterior:
            sides.add(OUTSIDE)
        return sorted(sides)

    def where(self, r: Room) -> str:
        return f"{r.name} ({self.level_names.get(r.level, f'level {r.level}')})"


Result = tuple[Status, str]
CHECKS: dict[str, Callable[[Context, dict], Result]] = {}


def check(name: str) -> Callable[[Callable[[Context, dict], Result]], Callable[[Context, dict], Result]]:
    def wrap(fn: Callable[[Context, dict], Result]) -> Callable[[Context, dict], Result]:
        CHECKS[name] = fn
        return fn

    return wrap


def run_check(c: IntentCheck, ctx: Context) -> Result:
    fn = CHECKS.get(c.type)
    if fn is None:
        return "unchecked", f"no check called {c.type}"
    return fn(ctx, c.params)


def _ok(ok: bool, measured: str) -> Result:
    return ("holds" if ok else "broken"), measured


@check("footprint")
def _footprint(ctx: Context, p: dict) -> Result:
    w, d = ctx.plan.footprint
    ok = abs(w - p["width_mm"]) <= 1 and abs(d - p["depth_mm"]) <= 1
    return _ok(ok, f"{w / 1000:.2f} x {d / 1000:.2f} m")


@check("levels")
def _levels(ctx: Context, p: dict) -> Result:
    n = len(ctx.plan.levels)
    return _ok(n == p["count"], f"{n} {'storey' if n == 1 else 'storeys'}")


@check("room_exists")
def _exists(ctx: Context, p: dict) -> Result:
    r = ctx.room(p)
    return _ok(r is not None, "there" if r else "not in the plan")


@check("room_area")
def _area(ctx: Context, p: dict) -> Result:
    r = ctx.room(p)
    if r is None:
        return "unchecked", "not in the plan"
    t = p["target_m2"]
    return _ok(r.area_m2 >= t * (1 - p["tolerance"]) - 1e-9, f"{r.area_m2:.1f} m²")


@check("room_min_area")
def _min_area(ctx: Context, p: dict) -> Result:
    r = ctx.room(p)
    if r is None:
        return "unchecked", "not in the plan"
    return _ok(r.area_m2 >= p["min_m2"] - 1e-9, f"{r.area_m2:.1f} m²")


@check("room_min_width")
def _min_width(ctx: Context, p: dict) -> Result:
    r = ctx.room(p)
    if r is None:
        return "unchecked", "not in the plan"
    x0, y0, x1, y1 = _dims(r)
    w = min(x1 - x0, y1 - y0) / 1000
    return _ok(w >= p["min_m"] - 1e-9, f"{w:.2f} m")


@check("room_dimension")
def _dimension(ctx: Context, p: dict) -> Result:
    r = ctx.room(p)
    if r is None:
        return "unchecked", "not in the plan"
    x0, y0, x1, y1 = _dims(r)
    dims = ((x1 - x0) / 1000, (y1 - y0) / 1000)
    v = p["value_m"]
    return _ok(any(abs(d - v) <= DIM_TOL * v for d in dims), f"{dims[0]:.2f} x {dims[1]:.2f} m")


@check("room_side")
def _side(ctx: Context, p: dict) -> Result:
    r = ctx.room(p)
    if r is None:
        return "unchecked", "not in the plan"
    W, D = ctx.plan.footprint
    t = max((w.thickness for w in ctx.plan.walls if w.exterior), default=0.0) + NEAR
    x0, y0, x1, y1 = _dims(r)
    faces = [
        s
        for s, ok in (("south", y0 <= t), ("north", y1 >= D - t), ("west", x0 <= t), ("east", x1 >= W - t))
        if ok
    ]
    if ctx.plan.outline:  # an L-shaped plan (stage D10): a room faces the way the outline beside it does
        faces = sorted(_outline_faces(ctx.plan.outline, r, t))
    return _ok(p["side"] in faces, f"faces {', '.join(faces) or 'no outside wall'}")


def _doors_between(ctx: Context, a: str, b: str) -> list:
    out = []
    for o in ctx.plan.openings:
        if o.kind == "window":
            continue
        names = {ctx.space_name(s) for s in o.connects} | ({OUTSIDE} if o.kind == "entrance" else set())
        if {a, b} <= names:
            out.append(o)
    return out


@check("door_width")
def _door(ctx: Context, p: dict) -> Result:
    doors = _doors_between(ctx, p["between"][0], p["between"][1])
    if not doors:
        return "unchecked", "no door between them"
    widest = max(o.width for o in doors)
    return _ok(widest >= p["min_mm"] - 1e-9, f"{widest:.0f} mm")


@check("daylight")
def _daylight(ctx: Context, p: dict) -> Result:
    r = ctx.room(p)
    if r is None:
        return "unchecked", "not in the plan"
    glass = (
        sum(o.width * o.height for o in ctx.plan.openings if o.kind == "window" and r.id in o.connects) / 1e6
    )
    ratio = glass / r.area_m2 if r.area_m2 else 0.0
    return _ok(ratio >= p["ratio"] - 1e-9, f"{ratio:.2f} of the floor area")


def _route(ctx: Context, p: dict):  # noqa: ANN202
    r = ctx.room(p)
    if r is None or ctx.flows is None:
        return r, None
    return r, next((x for x in ctx.flows.routes if x.room == r.id), None)


@check("reachable")
def _reachable(ctx: Context, p: dict) -> Result:
    r, route = _route(ctx, p)
    if r is None or ctx.flows is None:
        return "unchecked", "not in the plan" if r is None else "no routes worked out"
    return _ok(
        route is not None, f"{route.distance_m:.1f} m from the entrance" if route else "cannot be reached"
    )


@check("no_private_passage")
def _private(ctx: Context, p: dict) -> Result:
    r, route = _route(ctx, p)
    if r is None or ctx.flows is None or route is None:
        return "unchecked", "not in the plan" if r is None else "no route"
    passed = [ctx.by_id[x].name for x in route.through_private if x in ctx.by_id]
    return _ok(not passed, f"through {', '.join(passed)}" if passed else "through no private room")


@check("stair_rises")
def _stair(ctx: Context, p: dict) -> Result:
    r = ctx.room(p)
    if r is None or ctx.graph is None:
        return "unchecked", "not in the plan" if r is None else "no component graph"
    ups = [lk.target for lk in ctx.graph.links if lk.relation == "rises_to" and lk.source == r.id]
    return _ok(bool(ups), f"rises to {ctx.where(ctx.by_id[ups[0]])}" if ups else "rises to nothing")


def walls_between(ctx: Context, level: int, between: list[str]) -> list:
    """The walls on a storey that separate exactly these spaces (by name), however the layout split them."""
    want = sorted(between)
    return [w for w in ctx.plan.walls if w.level == level and ctx.wall_sides(w) == want]


@check("wall_over_wall")
def _over(ctx: Context, p: dict) -> Result:
    walls = walls_between(ctx, p["level"], p["between"])
    if not walls or ctx.flows is None:
        return "unchecked", "no such wall now" if not walls else "no load path worked out"
    beams = {m.id for m in ctx.flows.members if m.kind == "beam"}
    onto: dict[str, list[str]] = defaultdict(list)
    for t in ctx.flows.transfers:
        onto[t.source].append(t.target)
    on_beam = sorted({w.id for w in walls if set(onto[w.id]) & beams})
    if on_beam:
        return "broken", f"{', '.join(on_beam)} {'stands' if len(on_beam) == 1 else 'stand'} on a beam"
    return "holds", "stands on the wall under it" if len(walls) == 1 else "all stand on the walls under them"


@check("walls_on_beams")
def _on_beams(ctx: Context, p: dict) -> Result:
    if ctx.flows is None:
        return "unchecked", "no load path worked out"
    n = sum(1 for i in ctx.flows.issues if i.code == "WALL_ON_BEAM")
    return _ok(n <= p["most"], f"{n} {'wall stands' if n == 1 else 'walls stand'} on beams")


@check("no_columns")
def _columns(ctx: Context, p: dict) -> Result:
    if ctx.flows is None:
        return "unchecked", "no load path worked out"
    cols = [m.id for m in ctx.flows.members if m.kind == "column"]
    return _ok(not cols, f"{len(cols)} columns needed" if cols else "no columns needed")


@check("load_balance")
def _balance(ctx: Context, p: dict) -> Result:
    if ctx.flows is None:
        return "unchecked", "no load path worked out"
    d = ctx.flows.balance.difference_kN
    return _ok(abs(d) < 0.01, f"{ctx.flows.balance.foundations_kN:.0f} kN reaches the foundations")


# --- deriving the intents ---------------------------------------------------------------------------


class _Derive:
    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.out: dict[str, Intent] = {}
        self.knowledge: DomainKnowledge | None = None

    def why(self, rule_id: str, plain: str) -> str:
        """The plain words, then the pack's reason for the rule when its rule base has one (stage D5)."""
        k = rule_for(self.knowledge, rule_id)
        return f"{plain}: {k.why}" if k else plain

    def add(
        self,
        iid: str,
        kind: IntentKind,
        origin: Origin,
        statement: str,
        why: str,
        ctype: str,
        params: dict,
        parts: list[str],
        expected: str,
        source: SourceLocator | None = None,
    ) -> None:
        if iid in self.out:
            return
        c = IntentCheck(type=ctype, params=params)
        status, measured = run_check(c, self.ctx)
        self.out[iid] = Intent(
            id=iid,
            kind=kind,
            origin=origin,
            statement=statement,
            why=why,
            parts=parts,
            check=c,
            status=status,
            expected=expected,
            measured=measured,
            source=source,
        )

    def parts(self, p: dict) -> list[str]:
        r = self.ctx.room(p)
        return [r.id] if r else []

    def brief(self, brief: PlanBrief, source: SourceLocator | None, tolerance: float) -> None:
        def at(handle: str) -> SourceLocator | None:
            return source.model_copy(update={"handle": handle}) if source else None

        w, d = brief.footprint_width_m * 1000, brief.footprint_depth_m * 1000
        self.add(
            "footprint",
            "requirement",
            "brief",
            f"The building is {brief.footprint_width_m:g} m wide and {brief.footprint_depth_m:g} m deep",
            "the brief fixes the outside size",
            "footprint",
            {"width_mm": w, "depth_mm": d},
            ["building"],
            f"{w / 1000:.2f} x {d / 1000:.2f} m",
            at("footprint_width_m,footprint_depth_m"),
        )
        self.add(
            "levels",
            "requirement",
            "brief",
            f"{brief.levels} {'storey' if brief.levels == 1 else 'storeys'}",
            "the brief sets the storeys",
            "levels",
            {"count": brief.levels},
            ["building"],
            str(brief.levels),
            at("levels"),
        )
        for i, spec in enumerate(brief.rooms):
            p = {"name": spec.name, "level": spec.level}
            key = _place(spec.name, spec.level)
            where = f"{spec.name} ({self.ctx.level_names.get(spec.level, f'level {spec.level}')})"
            src = at(f"rooms[{i}]")
            self.add(
                f"exists:{key}",
                "requirement",
                "brief",
                f"The plan has {where}",
                f"the brief asks for {_kind(spec.type)}",
                "room_exists",
                p,
                self.parts(p),
                "there",
                src,
            )
            if spec.area_m2:
                self.add(
                    f"area:{key}",
                    "requirement",
                    "brief",
                    f"{where} has the {spec.area_m2:g} m² asked for",
                    f"the brief asks for {spec.area_m2:g} m²; a room may grow to fill the plan but not "
                    f"fall more than {tolerance:.0%} short (pack setting target_area_tolerance)",
                    "room_area",
                    {**p, "target_m2": spec.area_m2, "tolerance": tolerance},
                    self.parts(p),
                    f"≥ {spec.area_m2 * (1 - tolerance):.1f} m²",
                    src,
                )
            for label, v in (("width", spec.width_m), ("depth", spec.depth_m)):
                if v:
                    self.add(
                        f"{label}:{key}",
                        "requirement",
                        "brief",
                        f"{where} is {v:g} m {label}",
                        f"the brief fixes its {label}",
                        "room_dimension",
                        {**p, "value_m": v},
                        self.parts(p),
                        f"{v:g} m",
                        src,
                    )
            if spec.side != "any":
                self.add(
                    f"side:{key}",
                    "requirement",
                    "brief",
                    f"{where} faces {spec.side}",
                    f"the brief asks for it on the {spec.side} side",
                    "room_side",
                    {**p, "side": spec.side},
                    self.parts(p),
                    f"an outside wall on the {spec.side}",
                    src,
                )

    def rules(self, pack: PackJson) -> None:
        rules = pack.data.get("rules") or {}
        min_area, min_width = rules.get("min_area_m2") or {}, rules.get("min_width_m") or {}
        windowed = set(rules.get("windowed_types") or [])
        ctx = self.ctx
        for r in ctx.plan.rooms:
            p = {"name": r.name, "level": r.level}
            key, where = _place(r.name, r.level), ctx.where(r)
            if r.type in min_area:
                v = float(min_area[r.type])
                self.add(
                    f"min_area:{key}",
                    "rule",
                    "pack",
                    f"{where} is at least {v:g} m²",
                    self.why(f"min_area_m2.{r.type}", f"the pack's least area for {_kind(r.type)}"),
                    "room_min_area",
                    {**p, "min_m2": v},
                    [r.id],
                    f"≥ {v:g} m²",
                    pack.locator(f"rules.min_area_m2.{r.type}"),
                )
            if r.type in min_width:
                v = float(min_width[r.type])
                self.add(
                    f"min_width:{key}",
                    "rule",
                    "pack",
                    f"{where} is at least {v:g} m wide",
                    self.why(f"min_width_m.{r.type}", f"the pack's least width for {_kind(r.type)}"),
                    "room_min_width",
                    {**p, "min_m": v},
                    [r.id],
                    f"≥ {v:g} m",
                    pack.locator(f"rules.min_width_m.{r.type}"),
                )
            if r.type in windowed and "min_window_to_floor" in rules:
                v = float(rules["min_window_to_floor"])
                self.add(
                    f"daylight:{key}",
                    "rule",
                    "pack",
                    f"{where} has windows of at least {v:.0%} of its floor",
                    self.why(
                        "min_window_to_floor", f"{_kind(r.type)[0].upper()}{_kind(r.type)[1:]} needs daylight"
                    ),
                    "daylight",
                    {**p, "ratio": v},
                    [r.id],
                    f"≥ {v:.2f}",
                    pack.locator("rules.min_window_to_floor"),
                )
        for o in ctx.plan.openings:
            if o.kind == "window":
                continue
            names = sorted(
                {ctx.space_name(s) for s in o.connects} | ({OUTSIDE} if o.kind == "entrance" else set())
            )
            if len(names) != 2:
                continue
            setting = "min_entrance_width_mm" if o.kind == "entrance" else "min_door_width_mm"
            if setting not in rules:
                continue
            v = float(rules[setting])
            shown = " and ".join(n.split("@")[0] for n in names)
            what = "entrance" if o.kind == "entrance" else "door"
            self.add(
                f"door:{'|'.join(names)}",
                "rule",
                "pack",
                f"The {what} between {shown} is at least {v:.0f} mm wide",
                self.why(setting, "the pack's least clear width"),
                "door_width",
                {"between": names, "min_mm": v},
                [o.id],
                f"≥ {v:.0f} mm",
                pack.locator(f"rules.{setting}"),
            )

    def plan_as_it_stands(self) -> None:
        ctx = self.ctx
        if ctx.flows is None:
            return
        routes = {rt.room: rt for rt in ctx.flows.routes}
        for r in ctx.plan.rooms:
            p = {"name": r.name, "level": r.level}
            key, where = _place(r.name, r.level), ctx.where(r)
            route = routes.get(r.id)
            if route is None:
                continue  # not reachable now: D2 notes it; nothing to keep
            self.add(
                f"reach:{key}",
                "function",
                "plan",
                f"{where} can be reached from the entrance",
                "every room needs a way in",
                "reachable",
                p,
                [r.id, *route.doors[:1]],
                "a route",
            )
            if (
                not route.through_private and len(route.spaces) > 2
            ):  # straight in from outside: nothing to keep
                self.add(
                    f"private:{key}",
                    "function",
                    "plan",
                    f"{where} is reached without passing through a bedroom or bathroom",
                    "the plan does this now; keep it unless a change says otherwise",
                    "no_private_passage",
                    p,
                    [r.id],
                    "through no private room",
                )
        if ctx.graph is not None:
            for lk in ctx.graph.links:
                if lk.relation == "rises_to" and lk.source in ctx.by_id:
                    r = ctx.by_id[lk.source]
                    p = {"name": r.name, "level": r.level}
                    self.add(
                        f"stair:{_place(r.name, r.level)}",
                        "function",
                        "plan",
                        f"The stair in {ctx.where(r)} rises to the storey above",
                        "the upper storey is reached by it",
                        "stair_rises",
                        p,
                        [r.id, lk.target],
                        "rises to the storey above",
                    )
        beams = {m.id for m in ctx.flows.members if m.kind == "beam"}
        onto: dict[str, list[str]] = defaultdict(list)
        for t in ctx.flows.transfers:
            onto[t.source].append(t.target)
        ground = min((lv.index for lv in ctx.plan.levels), default=0)
        groups: dict[tuple[int, tuple[str, ...]], list[str]] = defaultdict(list)
        for w in ctx.plan.walls:
            if w.level != ground and onto.get(w.id):
                groups[(w.level, tuple(ctx.wall_sides(w)))].append(w.id)
        for (level, sides), ids in groups.items():
            if any(set(onto[i]) & beams for i in ids):
                continue
            shown = " and ".join("the outside" if n == OUTSIDE else n.split("@")[0] for n in sides)
            one = len(ids) == 1
            storey = ctx.level_names.get(level, f"level {level}")
            self.add(
                f"support:{level}:{'|'.join(sides)}",
                "structure",
                "plan",
                f"The {'wall' if one else 'walls'} between {shown} ({storey}) "
                f"{'stands on the wall under it' if one else 'stand on the walls under them'}",
                "a wall over a wall needs no beam; keep the walls lined up unless a change says otherwise",
                "wall_over_wall",
                {"level": level, "between": list(sides)},
                [*ids, *sorted({t for i in ids for t in onto[i]})],
                "on walls",
            )
        on_beams = sum(1 for i in ctx.flows.issues if i.code == "WALL_ON_BEAM")
        self.add(
            "walls_on_beams",
            "structure",
            "plan",
            f"No more than {on_beams} upper {'wall stands' if on_beams == 1 else 'walls stand'} on beams",
            "a wall over a wall needs no beam; a change should not add beams under walls without saying so",
            "walls_on_beams",
            {"most": on_beams},
            [],
            f"≤ {on_beams}",
        )
        if not any(m.kind == "column" for m in ctx.flows.members):
            self.add(
                "no_columns",
                "structure",
                "plan",
                "No columns are needed",
                "every load reaches the ground through walls, beams and footings",
                "no_columns",
                {},
                [],
                "none",
            )
        self.add(
            "balance",
            "structure",
            "plan",
            "All load reaches the foundations",
            "nothing is left unsupported",
            "load_balance",
            {},
            ["building"],
            "in balance",
        )


def design_intent(
    plan: FloorPlan,
    graph: BuildingGraph | None,
    flows: BuildingFlows | None,
    rules: PackJson | None,
    brief: PlanBrief | None = None,
    brief_source: SourceLocator | None = None,
    tolerance: float = 0.1,
    previous: DesignIntent | None = None,
    plan_uri: str | None = None,
    previous_uri: str | None = None,
    knowledge: DomainKnowledge | None = None,
) -> DesignIntent:
    """The plan's intents, each checked on it, and, for a change, what became of the previous plan's."""
    ctx = Context(plan, graph, flows)
    d = _Derive(ctx)
    d.knowledge = knowledge
    if brief is not None:
        d.brief(brief, brief_source, tolerance)
    if rules is not None:
        d.rules(rules)
    d.plan_as_it_stands()
    intents = list(d.out.values())
    changes = compare(previous, intents, ctx) if previous is not None else []
    return DesignIntent(
        plan_uri=plan_uri,
        previous_uri=previous_uri,
        intents=intents,
        changes=changes,
        sources=[s for s in (rules.locator() if rules else None, brief_source) if s is not None],
    )


def compare(previous: DesignIntent, intents: list[Intent], ctx: Context) -> list[IntentChange]:
    """What became of each intent the previous plan kept, on this plan; and which intents are new."""
    now = {i.id: i for i in intents}
    out: list[IntentChange] = []
    # Rooms and storeys the request took away: what was about them is gone because it was asked for.
    dropped = {
        p.id.split(":", 1)[1] for p in previous.intents if p.id.startswith("exists:") and p.id not in now
    }
    storeys = len(ctx.plan.levels)

    def why_gone(p: Intent, measured: str) -> str:
        params = p.check.params
        named = [_place(str(params["name"]), int(params.get("level", 0)))] if "name" in params else []
        named += [str(n) for n in params.get("between", [])]
        for key in named:
            if key in dropped:
                return f"{key.split('@')[0]} is no longer in the brief at that storey"
        level = params.get("level")
        levels = [int(k.rsplit("@", 1)[1]) for k in named if "@" in k] + (
            [int(level)] if level is not None else []
        )
        if any(lv >= storeys for lv in levels):
            return "that storey is no longer in the plan"
        return measured

    for p in previous.intents:
        if p.status != "holds":
            continue  # only what the previous plan kept can be broken by the change
        status, measured = run_check(p.check, ctx)
        n = now.get(p.id)
        verdict: Verdict
        note = ""
        if p.origin == "brief" and n is None:
            verdict, note = "dropped_by_request", "the brief no longer asks for it"
        elif p.origin == "brief" and n is not None and n.check.params != p.check.params:
            verdict, note = "changed_by_request", f"the brief now asks for {n.expected}"
        elif status == "holds":
            verdict = "kept"
        elif status == "broken":
            verdict = "broken"
        else:
            verdict, note = "gone", why_gone(p, measured)
        out.append(
            IntentChange(
                intent=p.id,
                statement=p.statement,
                verdict=verdict,
                before=p.measured,
                after=measured if status != "unchecked" else "",
                note=note,
            )
        )
    known = {p.id for p in previous.intents}
    for i in intents:
        if i.id not in known:
            out.append(IntentChange(intent=i.id, statement=i.statement, verdict="new", after=i.measured))
    return out


def summary(di: DesignIntent) -> dict:
    by_status: dict[str, int] = defaultdict(int)
    for i in di.intents:
        by_status[i.status] += 1
    verdicts: dict[str, int] = defaultdict(int)
    for c in di.changes:
        verdicts[c.verdict] += 1
    return {"intents": len(di.intents), "status": dict(by_status), "changes": dict(verdicts)}
