"""A floor plan as a building graph: components, what each is part of, and how they are linked (stage D1).

The builder is deterministic and reads only the ``floor_plan``, so a designed plan and a plan read from
a drawing give the same kind of graph. See ``edp_contracts.artifacts.building_graph`` for the components
and relations. What does not fit (an opening past the end of its wall, a room no wall bounds, a link to
a room that does not exist) is listed in ``issues`` and the graph is still written.
"""

import math
from collections import defaultdict

from edp_contracts.artifacts.building_graph import BuildingGraph, Component, GraphIssue, Link
from edp_contracts.artifacts.floor_plan import FloorPlan, Point, Room, Wall
from edp_floorplan.geometry import axis, extent, openings_by_wall, solid_runs
from edp_floorplan.plangeom import plan_outline, polygon_area

OUTSIDE = "outside"
BUILDING = "building"
TOL = 1.0  # mm: positions closer than this are the same
OPENING_NAME = {"door": "Door", "entrance": "Entrance door", "window": "Window"}


def level_id(index: int) -> str:
    return f"L{index}"


def segment_id(wall: str, n: int) -> str:
    return f"{wall}.s{n}"


def _inside(p: Point, polygon: list[Point]) -> bool:
    x, y = p
    hit = False
    for i in range(len(polygon)):
        (x1, y1), (x2, y2) = polygon[i], polygon[i - 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def _centroid(polygon: list[Point]) -> Point:
    a = cx = cy = 0.0
    for i in range(len(polygon)):
        (x0, y0), (x1, y1) = polygon[i - 1], polygon[i]
        c = x0 * y1 - x1 * y0
        a += c
        cx += (x0 + x1) * c
        cy += (y0 + y1) * c
    if abs(a) < 1e-9:
        n = len(polygon) or 1
        return (sum(p[0] for p in polygon) / n, sum(p[1] for p in polygon) / n)
    return (cx / (3 * a), cy / (3 * a))


def _distance_along(wall: Wall, p: Point) -> tuple[float, float]:
    """Where ``p`` falls on the wall's axis: (distance along it, distance off it)."""
    a = axis(wall)
    dx, dy = p[0] - a.origin[0], p[1] - a.origin[1]
    return dx * a.along[0] + dy * a.along[1], abs(dx * a.normal[0] + dy * a.normal[1])


def _overlaps(polygon: list[Point], wall: Wall) -> bool:
    """Whether the wall runs under the polygon: its middle, or either end, inside it."""
    mid = ((wall.start[0] + wall.end[0]) / 2, (wall.start[1] + wall.end[1]) / 2)
    return any(_inside(p, polygon) for p in (mid, wall.start, wall.end)) or _on_edge(mid, polygon)


def _on_edge(p: Point, polygon: list[Point]) -> bool:
    for i in range(len(polygon)):
        (x1, y1), (x2, y2) = polygon[i - 1], polygon[i]
        dx, dy = x2 - x1, y2 - y1
        n = math.hypot(dx, dy)
        if n == 0:
            continue
        t = ((p[0] - x1) * dx + (p[1] - y1) * dy) / (n * n)
        if -1e-9 <= t <= 1 + 1e-9 and abs((p[0] - x1) * dy - (p[1] - y1) * dx) / n <= TOL:
            return True
    return False


def _lands(p: Point, w: Wall) -> str | None:
    """Whether a wall end at ``p`` lands on wall ``w``: at one of its ends ("end"), on its run ("run")."""
    u, off = _distance_along(w, p)
    lo, hi = extent(w)
    reach = w.thickness / 2 + TOL
    if off > reach or u < lo - reach or u > hi + reach:
        return None
    return "end" if (u < lo + reach or u > hi - reach) else "run"


def _reach(walls: list[Wall]) -> float:
    return max((w.thickness for w in walls), default=0.0) + TOL


def _parallel(a: Wall, b: Wall) -> bool:
    aa, ab = axis(a), axis(b)
    return abs(aa.along[0] * ab.along[1] - aa.along[1] * ab.along[0]) < 1e-3


def _crossing(a: Wall, b: Wall) -> Point | None:
    (x1, y1), (x2, y2), (x3, y3), (x4, y4) = a.start, a.end, b.start, b.end
    d = (x2 - x1) * (y4 - y3) - (y2 - y1) * (x4 - x3)
    if abs(d) < 1e-9:
        return None
    t = ((x3 - x1) * (y4 - y3) - (y3 - y1) * (x4 - x3)) / d
    u = ((x3 - x1) * (y2 - y1) - (y3 - y1) * (x2 - x1)) / d
    return (x1 + t * (x2 - x1), y1 + t * (y2 - y1)) if 0 < t < 1 and 0 < u < 1 else None


class _Builder:
    def __init__(self, plan: FloorPlan) -> None:
        self.plan = plan
        self.components: dict[str, Component] = {}
        self.links: list[Link] = []
        self.seen: set[tuple[str, str, str]] = set()
        self.issues: list[GraphIssue] = []
        self.rooms = {r.id: r for r in plan.rooms}

    def add(self, c: Component) -> None:
        if c.id in self.components:
            self.issue("DUPLICATE_ID", c.id, f"{c.id} is used by more than one element; the first is kept")
            return
        self.components[c.id] = c
        if c.parent:
            self.link(c.parent, c.id, "contains")

    def link(self, source: str, target: str, relation: str, **attributes: object) -> None:
        key = (source, target, relation)
        if key in self.seen:
            return
        self.seen.add(key)
        self.links.append(Link(source=source, target=target, relation=relation, attributes=attributes))  # type: ignore[arg-type]

    def issue(self, code: str, component: str, message: str) -> None:
        self.issues.append(GraphIssue(code=code, component=component, message=message))

    def space(self, sid: str, by: str) -> str | None:
        """A room id or the outside; anything else is an issue."""
        if sid == OUTSIDE or sid in self.rooms:
            return sid
        self.issue("UNKNOWN_SPACE", by, f"{by} names {sid}, which is not a room in the plan")
        return None

    def build(self) -> BuildingGraph:
        plan = self.plan
        all_sources = [s for lv in plan.levels for s in lv.sources][:4]
        self.add(
            Component(
                id=BUILDING,
                kind="building",
                name=plan.name,
                attributes={
                    "footprint_mm": list(plan.footprint),
                    "levels": len(plan.levels),
                    "gross_area_m2": round(
                        polygon_area(plan_outline(plan.footprint, plan.outline)) * len(plan.levels) / 1e6, 2
                    ),
                },
                sources=all_sources,
            )
        )
        self.add(Component(id=OUTSIDE, kind="outside", name="Outside", parent=BUILDING))
        for lv in sorted(plan.levels, key=lambda lv: lv.index):
            self.add(
                Component(
                    id=level_id(lv.index),
                    kind="level",
                    name=lv.name,
                    level=lv.index,
                    parent=BUILDING,
                    attributes={"elevation_mm": lv.elevation, "height_mm": lv.height},
                    sources=lv.sources,
                )
            )
            if lv.index > 0:
                self.link(level_id(lv.index), level_id(lv.index - 1), "rests_on")
        levels = {lv.index for lv in plan.levels}
        self._rooms(levels)
        self._walls(levels)
        self._openings()
        self._slabs(levels)
        self._adjacency()
        self._junctions()
        self._stairs()
        for a, b in plan.open_links:
            if a in self.rooms and b in self.rooms:
                self.link(a, b, "opens_to")
            else:
                self.issue("UNKNOWN_SPACE", a, f"an open link names {a} and {b}, not both rooms in the plan")
        bounded = {lk.target for lk in self.links if lk.relation == "bounds"}
        for r in plan.rooms:
            if r.id not in bounded:
                self.issue("ROOM_UNBOUNDED", r.id, f"no wall of the plan bounds {r.name} ({r.id})")
        return BuildingGraph(components=list(self.components.values()), links=self.links, issues=self.issues)

    def _parent_level(self, index: int, by: str, levels: set[int]) -> str:
        if index in levels:
            return level_id(index)
        self.issue("UNKNOWN_LEVEL", by, f"{by} is on level {index}, which the plan does not have")
        return BUILDING

    def _rooms(self, levels: set[int]) -> None:
        for r in self.plan.rooms:
            self.add(
                Component(
                    id=r.id,
                    kind="room",
                    name=r.name,
                    level=r.level,
                    parent=self._parent_level(r.level, r.id, levels),
                    element=r.id,
                    attributes={
                        "type": r.type,
                        "area_m2": r.area_m2,
                        **({"target_area_m2": r.target_area_m2} if r.target_area_m2 else {}),
                    },
                    sources=r.sources,
                )
            )

    def _walls(self, levels: set[int]) -> None:
        by_wall = openings_by_wall(self.plan)
        for w in self.plan.walls:
            try:
                a = axis(w)
            except ValueError:
                self.issue("WALL_NO_LENGTH", w.id, f"wall {w.id} has no length; it is left out")
                continue
            self.add(
                Component(
                    id=w.id,
                    kind="wall",
                    name=f"{'Outside' if w.exterior else 'Inside'} wall {w.id}",
                    level=w.level,
                    parent=self._parent_level(w.level, w.id, levels),
                    element=w.id,
                    attributes={
                        "length_mm": round(a.length, 1),
                        "thickness_mm": w.thickness,
                        "height_mm": w.height,
                        "exterior": w.exterior,
                        "start": list(w.start),
                        "end": list(w.end),
                    },
                    sources=w.sources,
                )
            )
            for n, (u0, u1) in enumerate(solid_runs(w, by_wall.get(w.id, [])), start=1):
                self.add(
                    Component(
                        id=segment_id(w.id, n),
                        kind="wall_segment",
                        name=f"Wall {w.id}, solid part {n}",
                        level=w.level,
                        parent=w.id,
                        element=w.id,
                        attributes={
                            "from_mm": round(u0, 1),
                            "to_mm": round(u1, 1),
                            "length_mm": round(u1 - u0, 1),
                        },
                        sources=w.sources,
                    )
                )
            sides = [s for s in (self.space(s, w.id) for s in w.spaces) if s]
            if w.exterior and OUTSIDE not in sides:
                sides.append(OUTSIDE)
            for s in sides:
                self.link(w.id, s, "bounds")

    def _openings(self) -> None:
        walls = {w.id: w for w in self.plan.walls}
        for o in self.plan.openings:
            w = walls.get(o.wall)
            parent = (
                o.wall
                if w is not None and o.wall in self.components
                else self._parent_level(o.level, o.id, {lv.index for lv in self.plan.levels})
            )
            self.add(
                Component(
                    id=o.id,
                    kind="opening",
                    name=f"{OPENING_NAME[o.kind]} {o.id}",
                    level=o.level,
                    parent=parent,
                    element=o.id,
                    attributes={
                        "kind": o.kind,
                        "width_mm": o.width,
                        "height_mm": o.height,
                        "sill_mm": o.sill,
                        "offset_mm": o.offset,
                    },
                    sources=o.sources,
                )
            )
            if w is None:
                self.issue(
                    "OPENING_NO_WALL", o.id, f"{o.id} is placed on {o.wall}, which is not a wall in the plan"
                )
                continue
            self.link(w.id, o.id, "hosts")
            lo, hi = extent(w)
            if o.offset - o.width / 2 < lo - TOL or o.offset + o.width / 2 > hi + TOL:
                self.issue("OPENING_OFF_WALL", o.id, f"{o.id} runs past the end of wall {w.id}")
            spaces = [s for s in (self.space(s, o.id) for s in o.connects) if s]
            if o.kind == "window":
                for s in spaces:
                    if s != OUTSIDE:
                        self.link(o.id, s, "lights")
                continue
            if o.kind == "entrance" and OUTSIDE not in spaces:
                spaces.append(OUTSIDE)
            for s in spaces:
                self.link(o.id, s, "connects")
            if len(spaces) < 2:
                self.issue("DOOR_ONE_SIDE", o.id, f"door {o.id} joins only {', '.join(spaces) or 'nothing'}")

    def _slabs(self, levels: set[int]) -> None:
        top = max(levels, default=-1) + 1
        for s in self.plan.slabs:
            roof = s.level >= top
            parent = BUILDING if roof else self._parent_level(s.level, s.id, levels)
            self.add(
                Component(
                    id=s.id,
                    kind="slab",
                    name="Roof slab" if roof else f"Floor slab, {self._level_name(s.level)}",
                    level=None if roof else s.level,
                    parent=parent,
                    element=s.id,
                    attributes={"thickness_mm": s.thickness, "top_mm": s.top, "roof": roof},
                    sources=s.sources,
                )
            )
            below = s.level - 1
            if below < 0:
                continue  # the ground slab: what carries it is the foundation (stage D2)
            for w in self.plan.walls:
                if w.level == below and w.id in self.components and _overlaps(s.polygon, w):
                    self.link(s.id, w.id, "rests_on")
            for r in self.plan.rooms:
                if r.level == below and _inside(_centroid(r.polygon), s.polygon):
                    self.link(s.id, r.id, "covers")

    def _level_name(self, index: int) -> str:
        return next((lv.name for lv in self.plan.levels if lv.index == index), f"level {index}")

    def _adjacency(self) -> None:
        shared: dict[tuple[str, str], list[str]] = defaultdict(list)
        for w in self.plan.walls:
            rooms = sorted({s for s in w.spaces if s in self.rooms})
            for i, a in enumerate(rooms):
                for b in rooms[i + 1 :]:
                    shared[(a, b)].append(w.id)
        for (a, b), walls in sorted(shared.items()):
            self.link(a, b, "adjoins", walls=walls)

    def _junctions(self) -> None:
        """Where walls meet, as junctions: each wall end, and every wall that end lands on.

        A junction's kind comes from the arms that leave it: a wall ending there gives one arm, a wall
        running through gives two. Two arms are a corner (or ``inline``, one wall drawn in two pieces), three
        a tee, four or more a cross. Each pair of walls at a junction is linked with that kind and the point.
        """
        by_level: dict[int, list[Wall]] = defaultdict(list)
        for w in self.plan.walls:
            if w.id in self.components:
                by_level[w.level].append(w)
        for walls in by_level.values():
            done: list[tuple[Point, frozenset[str]]] = []
            for w in walls:
                for p in (w.start, w.end):
                    arms: dict[str, int] = {}
                    for other in walls:
                        how = _lands(p, other)
                        if how:
                            arms[other.id] = 1 if how == "end" else 2
                    members = frozenset(arms)
                    if len(members) < 2 or any(
                        m == members and math.dist(q, p) <= _reach(walls) for q, m in done
                    ):
                        continue
                    done.append((p, members))
                    n = sum(arms.values())
                    if n == 2:
                        a, b = (next(x for x in walls if x.id == m) for m in sorted(members))
                        kind = "inline" if _parallel(a, b) else "corner"
                    else:
                        kind = "tee" if n == 3 else "cross"
                    ids = sorted(members)
                    for k, a_id in enumerate(ids):
                        for b_id in ids[k + 1 :]:
                            self.link(a_id, b_id, "joins", kind=kind, at=[round(p[0], 1), round(p[1], 1)])
            for k, a in enumerate(walls):  # walls that cross with neither ending at the other
                for b in walls[k + 1 :]:
                    if (a.id, b.id, "joins") not in self.seen and (b.id, a.id, "joins") not in self.seen:
                        at = _crossing(a, b)
                        if at:
                            self.link(
                                a.id, b.id, "joins", kind="cross", at=[round(at[0], 1), round(at[1], 1)]
                            )

    def _stairs(self) -> None:
        stairs: dict[int, list[Room]] = defaultdict(list)
        for r in self.plan.rooms:
            if r.type == "stair":
                stairs[r.level].append(r)
        for index, lower in stairs.items():
            for r in lower:
                c = _centroid(r.polygon)
                for up in stairs.get(index + 1, []):
                    if _inside(c, up.polygon) or _inside(_centroid(up.polygon), r.polygon):
                        self.link(r.id, up.id, "rises_to")


def building_graph(plan: FloorPlan, plan_uri: str | None = None) -> BuildingGraph:
    """The plan's components, their containment tree and their links, with what did not fit."""
    graph = _Builder(plan).build()
    graph.plan_uri = plan_uri
    return graph


def summary(graph: BuildingGraph) -> dict:
    """Counts for block metrics: components by kind, links by relation, issues."""
    kinds: dict[str, int] = defaultdict(int)
    for c in graph.components:
        kinds[c.kind] += 1
    relations: dict[str, int] = defaultdict(int)
    for lk in graph.links:
        relations[lk.relation] += 1
    return {"components": dict(kinds), "links": dict(relations), "issues": len(graph.issues)}
