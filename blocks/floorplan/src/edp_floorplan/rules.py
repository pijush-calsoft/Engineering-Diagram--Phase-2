"""Room and layout rules for a floor plan (floor-plan phase B; OD-79, OD-80).

Rules come from ``domain_packs/residential/rules.json``, whose values are **illustrative**: no building
code has been chosen. Each rule gives one result per element it applies to, with the value, the limit
and the sources of both (the element's locators and the rule's row in the pack).

- ``min_area_m2.<type>``: a room's net area.
- ``min_width_m.<type>``: a room's clear width: the shorter side of the widest rectangle that fits inside its
  outline (a rectangular room's own; an L-shaped room is as wide as its wider arm, stage D10).
- ``min_door_width_mm`` / ``min_entrance_width_mm``: each door's clear width.
- ``door_clear_zone``: each door's clear zone (Pascal Editor's door keep-out: the leaf's sweep on the side it
  opens into, a walkway on the other) keeps clear of every other door's and the entrance's (stage D10).
- ``min_window_to_floor``: glazing area over floor area, for room types that need daylight.
- ``min_clear_height_mm``: storey height less the slab above, per level.
- ``access.reachable``: every room can be reached from the entrance through doors (and stairs).
- ``access.bedroom_private``: every bedroom can be reached without passing through another bedroom.
- ``access.through_room``: a room that can only be entered through another room is entered through a room
  type the pack allows for it (``through_hosts``: an en-suite through a bedroom, not a WC through a kitchen;
  stage D10).
- ``access.wet_room``: every level with a bedroom has a bathroom or WC.
- ``access.stair``: every level has a stair when there is more than one level.
"""

from collections import deque

from edp_contracts import SourceLocator
from edp_contracts.artifacts.domain_knowledge import DomainKnowledge
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanChecks, Room, RuleResult
from edp_floorplan.pack import PackError, PackJson
from edp_floorplan.plangeom import aabbs_overlap, clear_dims, door_keepout, point_in_polygon
from edp_floorplan.quantities import quantities


def _dims(room: Room) -> tuple[float, float]:
    """The sides of the widest rectangle inside the room's outline (mm)."""
    return clear_dims(room.polygon)


def _num(rules: dict, key: str) -> float:
    value = rules.get(key)
    if not isinstance(value, int | float):
        raise PackError(f"rules.json lacks a number for {key}")
    return float(value)


class _Checker:
    def __init__(self, plan: FloorPlan, pack: PackJson) -> None:
        self.plan = plan
        self.pack = pack
        rules = pack.data.get("rules")
        if not isinstance(rules, dict):
            raise PackError("rules.json has no 'rules' object")
        self.rules = rules
        self.out: list[RuleResult] = []

    def add(
        self,
        rule: str,
        element: str,
        title: str,
        passed: bool,
        message: str,
        sources: list[SourceLocator],
        value: float | None = None,
        limit: float | None = None,
        unit: str | None = None,
    ) -> None:
        self.out.append(
            RuleResult(
                rule=rule,
                element=element,
                title=title,
                value=None if value is None else round(value, 3),
                limit=limit,
                unit=unit,
                passed=passed,
                message=message,
                sources=[*sources, self.pack.locator(f"rules.{rule}")],
            )
        )

    def run(self) -> list[RuleResult]:
        self.sizes()
        self.doors()
        self.zones()
        self.daylight()
        self.heights()
        self.access()
        return self.out

    def sizes(self) -> None:
        areas = self.rules.get("min_area_m2") or {}
        widths = self.rules.get("min_width_m") or {}
        for r in self.plan.rooms:
            if r.type in areas:
                limit = float(areas[r.type])
                ok = r.area_m2 >= limit
                self.add(
                    f"min_area_m2.{r.type}",
                    r.id,
                    f"{r.type} area",
                    ok,
                    f"{r.name}: {r.area_m2:.2f} m² {'meets' if ok else 'is below'} the {limit:g} m² minimum",
                    r.sources,
                    r.area_m2,
                    limit,
                    "m2",
                )
            if r.type in widths:
                limit = float(widths[r.type])
                width = min(_dims(r)) / 1000
                ok = width >= limit
                self.add(
                    f"min_width_m.{r.type}",
                    r.id,
                    f"{r.type} width",
                    ok,
                    f"{r.name}: {width:.2f} m wide, {'meeting' if ok else 'below'} the {limit:g} m minimum",
                    r.sources,
                    width,
                    limit,
                    "m",
                )

    def doors(self) -> None:
        door = _num(self.rules, "min_door_width_mm")
        entrance = _num(self.rules, "min_entrance_width_mm")
        names = {r.id: r.name for r in self.plan.rooms}
        for o in self.plan.openings:
            if o.kind == "window":
                continue
            limit, rule = (
                (entrance, "min_entrance_width_mm") if o.kind == "entrance" else (door, "min_door_width_mm")
            )
            ok = o.width >= limit
            into = " and ".join(names.get(c, c) for c in o.connects)
            self.add(
                rule,
                o.id,
                "entrance width" if o.kind == "entrance" else "door width",
                ok,
                f"{o.kind.capitalize()} to {into}: {o.width:.0f} mm, "
                f"{'meeting' if ok else 'below'} {limit:g} mm",
                o.sources,
                o.width,
                limit,
                "mm",
            )

    def zones(self) -> None:
        plan = self.plan
        walls = {w.id: w for w in plan.walls}
        rooms = {r.id: r for r in plan.rooms}
        boxes = {}
        for o in plan.openings:
            if o.kind == "window" or o.wall not in walls:
                continue
            w = walls[o.wall]
            k = door_keepout(o.id, w.id, w.start, w.end, o.offset, o.width, "", clear_depth=o.width)
            room = rooms.get(o.connects[0]) if o.connects else None
            if k is not None and room is not None:
                reach = w.thickness / 2 + 50
                probe = (k.centre[0] + k.normal[0] * reach, k.centre[1] + k.normal[1] * reach)
                swing = "inward" if point_in_polygon(probe, room.polygon, False) else "outward"
                k = door_keepout(o.id, w.id, w.start, w.end, o.offset, o.width, swing, clear_depth=o.width)
            if k is not None:
                boxes[o.id] = (o, k.box)
        for oid, (o, box) in boxes.items():
            if o.kind != "door":
                continue
            clash = sorted(
                other
                for other, (p, b) in boxes.items()
                if other != oid and p.level == o.level and aabbs_overlap(box, b)
            )
            ok = not clash
            self.add(
                "door_clear_zone",
                o.id,
                "door opens clear of other doors",
                ok,
                f"Door {o.id} "
                + (
                    "opens clear of every other door"
                    if ok
                    else f"swings into the clear zone of {', '.join(clash)}"
                ),
                o.sources,
            )

    def daylight(self) -> None:
        ratio = _num(self.rules, "min_window_to_floor")
        types = set(self.rules.get("windowed_types") or [])
        for r in self.plan.rooms:
            if r.type not in types:
                continue
            glass = sum(
                o.width * o.height for o in self.plan.openings if o.kind == "window" and r.id in o.connects
            )
            w, d = _dims(r)  # the exact floor area: area_m2 is rounded to 0.01 m2
            value = glass / (w * d) if w * d > 0 else 0.0
            ok = value >= ratio - 1e-9
            self.add(
                "min_window_to_floor",
                r.id,
                "window to floor area",
                ok,
                f"{r.name}: glazing {value:.3f} of the floor area, {'meeting' if ok else 'below'} {ratio:g}",
                r.sources,
                value,
                ratio,
                None,
            )

    def heights(self) -> None:
        limit = _num(self.rules, "min_clear_height_mm")
        slabs = {s.level: s for s in self.plan.slabs}
        for lv in self.plan.levels:
            above = slabs.get(lv.index + 1)
            clear = lv.height - (above.thickness if above else 0.0)
            ok = clear >= limit
            self.add(
                "min_clear_height_mm",
                f"L{lv.index}",
                "clear room height",
                ok,
                f"{lv.name}: {clear:.0f} mm floor to ceiling, {'meeting' if ok else 'below'} {limit:g} mm",
                lv.sources,
                clear,
                limit,
                "mm",
            )

    def access(self) -> None:
        plan = self.plan
        rooms = {r.id: r for r in plan.rooms}
        links: dict[str, set[str]] = {r: set() for r in rooms}
        for o in plan.openings:
            if o.kind == "door" and len(o.connects) == 2:
                a, b = o.connects
                links[a].add(b)
                links[b].add(a)
        stairs = sorted((r for r in plan.rooms if r.type == "stair"), key=lambda r: r.level)
        for lower, upper in zip(stairs, stairs[1:], strict=False):
            if upper.level == lower.level + 1:
                links[lower.id].add(upper.id)
                links[upper.id].add(lower.id)
        # Rooms joined with no door: shares of an open-plan space, and a stair read from UP / DN marks.
        stair_levels: set[int] = set()
        for a, b in plan.open_links:
            if a in links and b in links:
                links[a].add(b)
                links[b].add(a)
                if rooms[a].level != rooms[b].level:
                    stair_levels |= {rooms[a].level, rooms[b].level}
        start = {c for o in plan.openings if o.kind == "entrance" for c in o.connects}
        bedrooms = set(self.rules.get("bedroom_types") or [])
        wet = set(self.rules.get("wet_types") or [])

        def reach(through: set[str]) -> set[str]:
            """Rooms reachable from the entrance, passing only through rooms in ``through``."""
            seen = set(start)
            todo = deque(r for r in start if r in through)
            while todo:
                cur = todo.popleft()
                for nxt in links[cur]:
                    if nxt not in seen:
                        seen.add(nxt)
                        if nxt in through:
                            todo.append(nxt)
            return seen

        everywhere = reach(set(rooms))
        for r in plan.rooms:
            ok = r.id in everywhere
            self.add(
                "access.reachable",
                r.id,
                "reached from the entrance",
                ok,
                f"{r.name} {'can' if ok else 'cannot'} be reached from the entrance",
                r.sources,
            )
        open_rooms = {rid for rid, r in rooms.items() if r.type not in bedrooms}
        for r in plan.rooms:
            if r.type not in bedrooms:
                continue
            ok = r.id in reach(open_rooms)
            self.add(
                "access.bedroom_private",
                r.id,
                "bedroom not reached through another bedroom",
                ok,
                f"{r.name} {'is' if ok else 'is not'} reached without passing through another bedroom",
                r.sources,
            )
        # A room the hall, stair or entrance does not lead to is entered through another room.
        hosts = self.rules.get("through_hosts") or {}
        # The room the entrance opens into leads on like a hall.
        direct = reach({rid for rid, r in rooms.items() if r.type in ("hall", "stair")} | start)
        for r in plan.rooms:
            if r.id in direct or r.type not in hosts:
                continue
            allowed = set(hosts[r.type])
            beside = sorted((rooms[n] for n in links[r.id] if n in rooms), key=lambda x: x.id)
            ok = any(n.type in allowed for n in beside)
            names = ", ".join(n.name for n in beside) or "no room"
            self.add(
                "access.through_room",
                r.id,
                "entered through a room that suits it",
                ok,
                f"{r.name} is entered through {names}; "
                + (
                    "that suits it"
                    if ok
                    else f"a {r.type} may be entered through {', '.join(sorted(allowed)) or 'no other room'}"
                ),
                r.sources,
            )
        for lv in plan.levels:
            on = [r for r in plan.rooms if r.level == lv.index]
            if any(r.type in bedrooms for r in on):
                ok = any(r.type in wet for r in on)
                self.add(
                    "access.wet_room",
                    f"L{lv.index}",
                    "bathroom or WC on a level with bedrooms",
                    ok,
                    f"{lv.name} {'has' if ok else 'has no'} bathroom or WC for its bedrooms",
                    lv.sources,
                )
            if len(plan.levels) > 1:
                ok = any(r.type == "stair" for r in on) or lv.index in stair_levels
                self.add(
                    "access.stair",
                    f"L{lv.index}",
                    "stair on every level",
                    ok,
                    f"{lv.name} {'has' if ok else 'has no'} stair",
                    lv.sources,
                )


def check_rules(
    plan: FloorPlan, pack: PackJson, plan_uri: str, knowledge: DomainKnowledge | None = None
) -> PlanChecks:
    """Every rule on the plan; with the pack's rule base (stage D5), each result says why the rule exists
    and the clause it follows."""
    results = _Checker(plan, pack).run()
    if knowledge is not None:
        rules = {r.id: r for r in knowledge.rules}
        results = [
            r.model_copy(update={"category": k.category, "why": k.why, "clause": k.clause})
            if (k := rules.get(r.rule)) is not None
            else r
            for r in results
        ]
    failed = sum(1 for r in results if not r.passed)
    return PlanChecks(
        plan_uri=plan_uri,
        pack=pack.path.parent.name,
        rules_sha256=pack.sha256,
        illustrative=pack.illustrative,
        results=results,
        passed=len(results) - failed,
        failed=failed,
        quantities=quantities(plan),
    )
