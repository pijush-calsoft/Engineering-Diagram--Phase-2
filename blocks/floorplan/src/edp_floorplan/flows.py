"""What flows through a floor plan (stage D2): its load path, its walking routes and its dependencies.

Reads the ``floor_plan``, its ``building_graph`` (stage D1) and two pack files: ``structure.json`` for the
slab loads and ``flows.json`` for the rest. The result is the ``building_flows`` artifact; see
``edp_contracts.artifacts.building_flows`` for what each part means.

The load path is a first screen, not a design: loads are characteristic, rooms are taken as their bounding
rectangles, beam and column self weight is left out, and a beam passes its load to its two ends in equal
halves. Each of these is written in ``assumptions`` so the report can say so.
"""

import heapq
import math
from collections import defaultdict
from dataclasses import dataclass, field

from edp_contracts.artifacts.building_flows import (
    BuildingFlows,
    ComponentLoad,
    Dependency,
    DependencyKind,
    FlowIssue,
    LoadBalance,
    LoadTransfer,
    Member,
    PanelLoad,
    Route,
)
from edp_contracts.artifacts.building_graph import BuildingGraph
from edp_contracts.artifacts.floor_plan import FloorPlan, Point, Room, Wall
from edp_floorplan.geometry import axis, extent
from edp_floorplan.pack import PackError, PackJson
from edp_floorplan.plangeom import largest_rectangle, point_in_polygon, polygon_area, rectangles

OUTSIDE = "outside"
TOL = 50.0  # mm: how far off a face a wall may sit and still count as on it
ASSUMPTIONS = [
    "Loads are characteristic: self weight, finishes and imposed load, every factor 1.0.",
    "Each room is taken as its bounding rectangle; the slab over it is one panel.",
    "A room edge with walls along less than the pack's share of it gets a beam along that edge.",
    "A beam passes its load to its two ends in equal halves; beam and column self weight are left out.",
    "Walls bear on the walls directly under them; a wall with too little wall under it gets a beam.",
    "Ground-floor walls stand on strip foundations; the ground slab bears on the ground.",
    "Routes run room centre to door centre to room centre; a stair flight adds the pack's walking length.",
]


@dataclass(frozen=True)
class Settings:
    slab_density: float  # kN/m3
    finishes: float  # kN/m2
    imposed_floor: float
    imposed_roof: float
    wall_density: float  # kN/m3
    one_way_ratio: float
    edge_wall_cover: float
    min_support: float
    lintel_bearing: float  # mm
    strip_projection: float  # mm past each face of the wall
    pad_size: float  # mm
    private_types: frozenset[str]
    stair_flight: float  # mm
    max_route: float  # m


def settings(structure: PackJson, flows: PackJson) -> Settings:
    s, f = structure.data, flows.data
    try:
        return Settings(
            slab_density=float(s["concrete"]["density_kN_m3"]),
            finishes=float(s["loads_kN_m2"]["finishes"]),
            imposed_floor=float(s["loads_kN_m2"]["imposed_floor"]),
            imposed_roof=float(s["loads_kN_m2"]["imposed_roof"]),
            wall_density=float(f["walls"]["density_kN_m3"]),
            one_way_ratio=float(f["spans"]["one_way_ratio"]),
            edge_wall_cover=float(f["spans"]["edge_wall_cover"]),
            min_support=float(f["walls_on_walls"]["min_support"]),
            lintel_bearing=float(f["lintels"]["bearing_mm"]),
            strip_projection=float(f["foundations"]["strip_projection_mm"]),
            pad_size=float(f["foundations"]["pad_size_mm"]),
            private_types=frozenset(f["routes"]["private_types"]),
            stair_flight=float(f["routes"]["stair_flight_mm"]),
            max_route=float(f["routes"]["max_route_m"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise PackError(f"structure.json or flows.json is missing or has a bad value: {exc}") from exc


# --- geometry ---------------------------------------------------------------------------------------


def _bbox(room: Room) -> tuple[float, float, float, float]:
    xs = [p[0] for p in room.polygon]
    ys = [p[1] for p in room.polygon]
    return min(xs), min(ys), max(xs), max(ys)


def _centre(room: Room) -> Point:
    """A point in the room: the middle of the largest rectangle inside it (a rectangle's own middle)."""
    x0, y0, x1, y1 = largest_rectangle(room.polygon) if len(room.polygon) > 4 else _bbox(room)
    return ((x0 + x1) / 2, (y0 + y1) / 2)


def _inside_edge(room: Room, p0: Point, p1: Point) -> bool:
    """Whether an edge of one of a room's rectangles runs inside the room (between two of its rectangles)."""
    mx, my = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
    nx, ny = (0.0, 1.0) if p0[1] == p1[1] else (1.0, 0.0)
    return point_in_polygon((mx + nx, my + ny), room.polygon, False) and point_in_polygon(
        (mx - nx, my - ny), room.polygon, False
    )


def _unit(p0: Point, p1: Point) -> tuple[Point, float]:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    n = math.hypot(dx, dy)
    return ((dx / n, dy / n) if n else (0.0, 0.0)), n


def _seg_distance(p: Point, a: Point, b: Point) -> float:
    d, n = _unit(a, b)
    if n == 0:
        return math.dist(p, a)
    t = max(0.0, min(n, (p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]))
    return math.dist(p, (a[0] + t * d[0], a[1] + t * d[1]))


def _wall_line(w: Wall) -> tuple[Point, Point]:
    """The wall's centreline, run on to its extent (outside walls close their corners)."""
    a = axis(w)
    lo, hi = extent(w)
    return a.at(lo), a.at(hi)


def _along(w: Wall, p0: Point, p1: Point, tol: float) -> float:
    """How much of the line p0-p1 the wall runs along (mm): parallel, within ``tol`` of it."""
    d, n = _unit(p0, p1)
    a = axis(w)
    if n == 0 or abs(a.along[0] * d[1] - a.along[1] * d[0]) > 1e-3:
        return 0.0
    if abs((w.start[0] - p0[0]) * -d[1] + (w.start[1] - p0[1]) * d[0]) > tol:
        return 0.0
    s, e = _wall_line(w)
    ts = (s[0] - p0[0]) * d[0] + (s[1] - p0[1]) * d[1]
    te = (e[0] - p0[0]) * d[0] + (e[1] - p0[1]) * d[1]
    return max(0.0, min(n, max(ts, te)) - max(0.0, min(ts, te)))


def _r(x: float, nd: int = 2) -> float:
    return round(x, nd) + 0.0  # + 0.0: no "-0.0" in the artifact


# --- the analysis -----------------------------------------------------------------------------------


@dataclass
class _Beam:
    id: str
    level: int
    p0: Point
    p1: Point
    host: str | None
    reason: str
    load: float = 0.0


@dataclass
class _Column:
    id: str
    level: int
    at: Point
    reason: str
    load: float = 0.0


@dataclass
class _State:
    received: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    own: dict[str, float] = field(default_factory=dict)
    transfers: list[LoadTransfer] = field(default_factory=list)
    beams: list[_Beam] = field(default_factory=list)
    columns: list[_Column] = field(default_factory=list)
    pads: list[tuple[str, Point, float]] = field(default_factory=list)
    issues: list[FlowIssue] = field(default_factory=list)


class _Flows:
    def __init__(self, plan: FloorPlan, graph: BuildingGraph, s: Settings) -> None:
        self.plan, self.graph, self.s = plan, graph, s
        ids = {c.id for c in graph.components}
        self.walls = [w for w in plan.walls if w.id in ids and w.start != w.end]
        self.by_level: dict[int, list[Wall]] = defaultdict(list)
        for w in self.walls:
            self.by_level[w.level].append(w)
        self.rooms = {r.id: r for r in plan.rooms}
        self.levels = sorted(lv.index for lv in plan.levels)
        self.st = _State()
        self.panels: list[PanelLoad] = []

    def give(self, source: str, target: str, load: float, how: str) -> None:
        if load <= 0:
            return
        self.st.received[target] += load
        self.st.transfers.append(LoadTransfer(source=source, target=target, load_kN=_r(load, 3), how=how))

    def wall_own(self, w: Wall) -> float:
        length = axis(w).length
        holes = sum(o.width * o.height for o in self.plan.openings if o.wall == w.id)
        area = max(0.0, w.height * length - holes) / 1e6
        return self.s.wall_density * w.thickness / 1000 * area

    def beam(self, level: int, p0: Point, p1: Point, host: str | None, reason: str) -> _Beam:
        for b in self.st.beams:  # the same edge seen from the rooms on both sides is one beam
            if b.level == level and {_key(b.p0), _key(b.p1)} == {_key(p0), _key(p1)}:
                return b
        b = _Beam(f"B{len(self.st.beams) + 1}", level, p0, p1, host, reason)
        self.st.beams.append(b)
        return b

    def support_at(self, p: Point, level: int) -> Wall | None:
        best: tuple[float, Wall] | None = None
        for w in self.by_level.get(level, []):
            s, e = _wall_line(w)
            d = _seg_distance(p, s, e)
            if d <= w.thickness / 2 + TOL and (best is None or d < best[0]):
                best = (d, w)
        return best[1] if best else None

    # -- slab panels ------------------------------------------------------------------------------

    def panels_on(self, level: int) -> None:
        """The slab over ``level``: each room's panel to the walls (or beams) along its edges."""
        slab = next((sl for sl in self.plan.slabs if sl.level == level + 1), None)
        if slab is None:
            return
        roof = slab.level >= len(self.plan.levels)
        q = self.s.slab_density * slab.thickness / 1000 + self.s.finishes
        q += self.s.imposed_roof if roof else self.s.imposed_floor
        stairs_up = {lk.source for lk in self.graph.links if lk.relation == "rises_to"}
        for r in self.plan.rooms:
            if r.level != level:
                continue
            area = polygon_area(r.polygon) / 1e6
            if r.id in stairs_up:
                self.panels.append(
                    PanelLoad(
                        slab=slab.id,
                        room=r.id,
                        span="none",
                        area_m2=_r(area),
                        q_kN_m2=_r(q, 3),
                        load_kN=0.0,
                        to="none",
                    )
                )
                continue
            # A rectangular room is one panel; an L-shaped one (stage D10) is spanned as its rectangles, and
            # the share of an edge inside the room (between two of them) goes to that rectangle's other edges.
            pieces = rectangles(r.polygon) or [_bbox(r)]
            bx0, by0, bx1, by1 = largest_rectangle(r.polygon) if len(pieces) > 1 else pieces[0]
            short, long_ = min(bx1 - bx0, by1 - by0), max(bx1 - bx0, by1 - by0)
            one_way = short > 0 and long_ / short >= self.s.one_way_ratio
            total = q * area
            self.panels.append(
                PanelLoad(
                    slab=slab.id,
                    room=r.id,
                    span="one_way" if one_way else "two_way",
                    area_m2=_r(area),
                    q_kN_m2=_r(q, 3),
                    load_kN=_r(total, 3),
                    to="walls",
                )
            )
            self.st.own[slab.id] = self.st.own.get(slab.id, 0.0) + total
            for x0, y0, x1, y1 in pieces:
                self.spread(r, slab.id, level, q, (x0, y0, x1, y1), len(pieces) > 1)

    def spread(
        self, r: Room, slab: str, level: int, q: float, piece: tuple[float, float, float, float], split: bool
    ) -> None:
        """One rectangle of a room's slab panel: its load to the walls along its edges (a beam where none)."""
        x0, y0, x1, y1 = piece
        dx, dy = x1 - x0, y1 - y0
        area = dx * dy / 1e6
        short, long_ = min(dx, dy), max(dx, dy)
        one_way = short > 0 and long_ / short >= self.s.one_way_ratio
        # edges: (p0, p1, length); along x for the south and north edges
        edges = [
            ((x0, y0), (x1, y0), dx),
            ((x0, y1), (x1, y1), dx),
            ((x0, y0), (x0, y1), dy),
            ((x1, y0), (x1, y1), dy),
        ]
        shares = []
        for _p0, _p1, n in edges:
            if one_way:
                share = area / 2 if n == long_ else 0.0
            else:
                tri = (short / 1000) ** 2 / 4
                if dx == dy:
                    share = area / 4
                else:
                    share = tri if n == short else (area - 2 * tri) / 2
            shares.append(share)
        if split:
            inner = [_inside_edge(r, p0, p1) for p0, p1, _ in edges]
            moved = sum(sh for sh, i in zip(shares, inner, strict=True) if i)
            rest = sum(n for (_, _, n), i in zip(edges, inner, strict=True) if not i)
            shares = [
                0.0 if i else sh + moved * n / rest
                for sh, i, (_, _, n) in zip(shares, inner, edges, strict=True)
            ]
        for (p0, p1, n), share in zip(edges, shares, strict=True):
            load = q * share
            if load <= 0:
                continue
            how = f"{'one' if one_way else 'two'}-way span over {r.name}"
            on = [(w, _along(w, p0, p1, w.thickness / 2 + TOL)) for w in self.by_level.get(level, [])]
            on = [(w, a) for w, a in on if a > 0]
            cover = sum(a for _, a in on) / n if n else 0.0
            if cover >= self.s.edge_wall_cover:
                for w, a in on:
                    self.give(slab, w.id, load * a / sum(x for _, x in on), how)
            else:
                b = self.beam(
                    level,
                    p0,
                    p1,
                    slab,
                    f"the slab over {r.name} has no wall along this edge to rest on",
                )
                self.give(slab, b.id, load, how)

    # -- beams and columns ------------------------------------------------------------------------

    def beams_on(self, level: int) -> None:
        for b in [b for b in self.st.beams if b.level == level]:
            load = self.st.received.get(b.id, 0.0)
            for p in (b.p0, b.p1):
                w = self.support_at(p, level)
                if w is not None:
                    self.give(b.id, w.id, load / 2, "beam end")
                else:
                    c = _Column(
                        f"C{len(self.st.columns) + 1}",
                        level,
                        p,
                        f"beam {b.id} ends at ({p[0]:.0f}, {p[1]:.0f}) with no wall under it",
                    )
                    self.st.columns.append(c)
                    self.st.issues.append(FlowIssue(code="COLUMN_INFERRED", component=c.id, message=c.reason))
                    self.give(b.id, c.id, load / 2, "beam end")

    def columns_on(self, level: int) -> None:
        for c in [c for c in self.st.columns if c.level == level]:
            load = self.st.received.get(c.id, 0.0)
            if level == min(self.levels, default=0):
                pid = f"PF{len(self.st.pads) + 1}"
                self.st.pads.append((pid, c.at, load))
                self.give(c.id, pid, load, "foundation")
                continue
            w = self.support_at(c.at, level - 1)
            if w is not None:
                self.give(c.id, w.id, load, "column")
            else:
                below = _Column(
                    f"C{len(self.st.columns) + 1}",
                    level - 1,
                    c.at,
                    f"column {c.id} has no wall under it on the storey below",
                )
                self.st.columns.append(below)
                self.give(c.id, below.id, load, "column")

    # -- walls --------------------------------------------------------------------------------------

    def walls_on(self, level: int) -> None:
        lowest = level == min(self.levels, default=0)
        for w in self.by_level.get(level, []):
            own = self.wall_own(w)
            self.st.own[w.id] = own
            total = own + self.st.received.get(w.id, 0.0)
            if lowest:
                self.give(w.id, f"F.{w.id}", total, "foundation")
                continue
            under = [
                (u, _along(u, *_wall_line(w), max(w.thickness, u.thickness) / 2 + TOL))
                for u in self.by_level.get(level - 1, [])
            ]
            under = [(u, a) for u, a in under if a > 0]
            length = math.dist(*_wall_line(w))
            if length and sum(a for _, a in under) / length >= self.s.min_support:
                for u, a in under:
                    self.give(w.id, u.id, total * a / sum(x for _, x in under), "wall above")
                continue
            cover = sum(a for _, a in under) / length if length else 0.0
            b = self.beam(
                level - 1,
                w.start,
                w.end,
                w.id,
                f"wall {w.id} above has wall under only {cover:.0%} of its length",
            )
            self.st.issues.append(
                FlowIssue(
                    code="WALL_ON_BEAM",
                    component=w.id,
                    message=f"only {cover:.0%} of wall {w.id} has wall under it on the storey below, so it "
                    f"stands on beam {b.id}",
                )
            )
            self.give(w.id, b.id, total, "wall above")

    def load_path(self) -> None:
        for level in sorted(self.levels, reverse=True):
            self.panels_on(level)
            self.beams_on(level)
            self.columns_on(level)
            self.walls_on(level)
        ground = next((sl for sl in self.plan.slabs if sl.level == min(self.levels, default=0)), None)
        if ground is not None:
            q = self.s.slab_density * ground.thickness / 1000 + self.s.finishes + self.s.imposed_floor
            for r in self.plan.rooms:
                if r.level == ground.level:
                    area = polygon_area(r.polygon) / 1e6
                    self.panels.append(
                        PanelLoad(
                            slab=ground.id,
                            room=r.id,
                            span="none",
                            area_m2=_r(area),
                            q_kN_m2=_r(q, 3),
                            load_kN=_r(q * area, 3),
                            to="ground",
                        )
                    )

    # -- routes ---------------------------------------------------------------------------------------

    def routes(self) -> tuple[list[Route], dict[str, int]]:
        """Walking routes from the entrance: door to door across each room, then to the room's centre.

        A portal is a way between two spaces: a door (one point on both sides), an open link (the point
        midway between the two rooms' centres) or a stair flight (each room's centre, plus the flight's
        walking length). A route state is "came through portal p into room r", at p's point in r."""
        walls = {w.id: w for w in self.plan.walls}
        openings = {o.id: o for o in self.plan.openings}
        spaces: dict[str, list[str]] = defaultdict(list)  # door: the spaces it joins
        for lk in self.graph.links:
            if lk.relation == "connects":
                spaces[lk.source].append(lk.target)
        portals: list[
            tuple[str | None, str, Point, str, Point, float]
        ] = []  # label, a, at in a, b, at in b, extra
        for did, sp in spaces.items():
            o = openings.get(did)
            w = walls.get(o.wall) if o else None
            if o is None or w is None:
                continue
            at = axis(w).at(o.offset)
            for i, a in enumerate(sp):
                for b in sp[i + 1 :]:
                    portals.append((did, a, at, b, at, 0.0))
        for lk in self.graph.links:
            if lk.source not in self.rooms or lk.target not in self.rooms:
                continue
            ca, cb = _centre(self.rooms[lk.source]), _centre(self.rooms[lk.target])
            if lk.relation == "opens_to":
                mid = ((ca[0] + cb[0]) / 2, (ca[1] + cb[1]) / 2)
                portals.append((None, lk.source, mid, lk.target, mid, 0.0))
            elif lk.relation == "rises_to":
                portals.append(
                    (f"stair:{lk.source}:{lk.target}", lk.source, ca, lk.target, cb, self.s.stair_flight)
                )
        by_room: dict[str, list[tuple[int, Point, str, Point]]] = defaultdict(
            list
        )  # room: (portal, here, to, there)
        for i, (_, a, pa, b, pb, _x) in enumerate(portals):
            by_room[a].append((i, pa, b, pb))
            by_room[b].append((i, pb, a, pa))
        edges: dict[str, list[tuple[str, float, str | None]]] = defaultdict(list)
        for i, _here, to, _there in by_room.get(OUTSIDE, []):
            if to != OUTSIDE:
                edges[OUTSIDE].append((f"p{i}>{to}", portals[i][5], portals[i][0]))
        for room, ways in by_room.items():
            if room == OUTSIDE:
                continue
            for i, _here, _to, _there in ways:  # entered through portal i into ``room``
                node = f"p{i}>{room}"
                x = portals[i][2] if portals[i][1] == room else portals[i][4]
                edges[node].append((f"room:{room}", math.dist(x, _centre(self.rooms[room])), None))
                for j, at_j, to_j, _ in ways:
                    if j != i and to_j != OUTSIDE:
                        edges[node].append(
                            (f"p{j}>{to_j}", math.dist(x, at_j) + portals[j][5], portals[j][0])
                        )
        private = {rid for rid, r in self.rooms.items() if r.type in self.s.private_types}
        held = {n for n in edges if ">" in n and n.split(">", 1)[1] in private}
        free = _shortest(edges, OUTSIDE, set())
        public = _shortest(edges, OUTSIDE, held)
        routes: list[Route] = []
        use: dict[str, int] = defaultdict(int)
        for r in self.plan.rooms:
            best = public.get(f"room:{r.id}") or free.get(f"room:{r.id}")
            if best is None:
                self.st.issues.append(
                    FlowIssue(
                        code="ROOM_UNREACHABLE",
                        component=r.id,
                        message=f"{r.name} cannot be reached from an entrance through doors or open links",
                    )
                )
                continue
            dist, nodes, steps = best
            path = [OUTSIDE]
            for n in nodes[1:]:
                rid = n.split(">", 1)[1] if ">" in n else n.removeprefix("room:")
                if rid != path[-1]:
                    path.append(rid)
            passed = [p for p in path[1:-1] if p in private]
            if passed:
                names = ", ".join(self.rooms[p].name for p in passed)
                self.st.issues.append(
                    FlowIssue(
                        code="ROUTE_THROUGH_PRIVATE",
                        component=r.id,
                        message=f"the only way to {r.name} passes through {names}",
                    )
                )
            metres = dist / 1000
            if metres > self.s.max_route:
                self.st.issues.append(
                    FlowIssue(
                        code="ROUTE_LONG",
                        component=r.id,
                        message=f"{r.name} is {metres:.1f} m from the entrance, over the pack's "
                        f"{self.s.max_route:.0f} m",
                    )
                )
            doors = [s for s in steps if s]
            for step in doors:
                if not step.startswith("stair:"):
                    use[step] += 1
            routes.append(
                Route(room=r.id, spaces=path, doors=doors, distance_m=_r(metres, 1), through_private=passed)
            )
        return routes, dict(sorted(use.items()))


def _key(p: Point) -> tuple[int, int]:
    return round(p[0] / 10), round(p[1] / 10)


def _shortest(
    edges: dict[str, list[tuple[str, float, str | None]]], start: str, avoid: set[str]
) -> dict[str, tuple[float, list[str], list[str | None]]]:
    """Dijkstra from ``start``; from a node in ``avoid`` a route may only end (go on to a ``room:`` node)."""
    best: dict[str, tuple[float, list[str], list[str | None]]] = {start: (0.0, [start], [])}
    heap: list[tuple[float, str]] = [(0.0, start)]
    while heap:
        d, n = heapq.heappop(heap)
        if d > best[n][0]:
            continue
        for m, w, step in sorted(edges.get(n, []), key=lambda e: (e[0], e[1])):
            if n in avoid and not m.startswith("room:"):
                continue
            nd = d + w
            if m not in best or nd < best[m][0] - 1e-9:
                best[m] = (nd, [*best[n][1], m], [*best[n][2], step])
                heapq.heappush(heap, (nd, m))
    best.pop(start, None)
    return best


def _dependencies(
    graph: BuildingGraph, transfers: list[LoadTransfer], routes: list[Route], lintels: list[Member]
) -> list[Dependency]:
    out: dict[tuple[str, str, str], Dependency] = {}

    def dep(source: str, target: str, kind: DependencyKind, reason: str) -> None:
        if source != target and target != OUTSIDE and source != OUTSIDE:
            out.setdefault(
                (source, target, kind), Dependency(source=source, target=target, kind=kind, reason=reason)
            )

    for lk in graph.links:
        if lk.relation == "bounds":
            dep(lk.source, lk.target, "geometry", "the wall sets an edge of the room")
        elif lk.relation == "hosts":
            dep(lk.source, lk.target, "geometry", "the opening sits in the wall")
        elif lk.relation == "joins":
            kind = lk.attributes.get("kind", "joint")
            dep(lk.source, lk.target, "geometry", f"the walls meet ({kind})")
            dep(lk.target, lk.source, "geometry", f"the walls meet ({kind})")
        elif lk.relation == "connects":
            dep(lk.source, lk.target, "circulation", "the door is a way into the room")
        elif lk.relation == "lights":
            dep(lk.source, lk.target, "daylight", "the window lights the room")
        elif lk.relation == "covers":
            dep(lk.target, lk.source, "geometry", "the room below sets a span of the slab")
        elif lk.relation == "rises_to":
            dep(lk.source, lk.target, "geometry", "the stair rises into it")
            dep(lk.target, lk.source, "geometry", "the stair comes up from it")
    for t in transfers:
        dep(t.source, t.target, "load", f"passes {t.load_kN:.1f} kN to it ({t.how})")
        dep(t.target, t.source, "support", "holds it up")
    for lt in lintels:
        if lt.host:
            dep(lt.host, lt.id, "geometry", "the lintel spans the opening")
    for r in routes:
        for d in r.doors:
            if not d.startswith("stair:"):
                dep(d, r.room, "circulation", "on the route from the entrance")
        for s in r.spaces[1:-1]:
            dep(s, r.room, "circulation", "on the route from the entrance")
    return sorted(out.values(), key=lambda d: (d.source, d.target, d.kind))


def impact(dependencies: list[Dependency]) -> dict[str, list[str]]:
    """Per component: its direct dependants, then everything further down the load path from them."""
    direct: dict[str, set[str]] = defaultdict(set)
    load: dict[str, set[str]] = defaultdict(set)
    for d in dependencies:
        direct[d.source].add(d.target)
        if d.kind == "load":
            load[d.source].add(d.target)
    out: dict[str, list[str]] = {}
    for src in sorted(direct):
        seen = set(direct[src])
        todo = [*direct[src], src]
        while todo:
            n = todo.pop()
            for m in load.get(n, ()):
                if m not in seen:
                    seen.add(m)
                    todo.append(m)
        seen.discard(src)
        out[src] = sorted(seen)
    return out


def building_flows(
    plan: FloorPlan,
    graph: BuildingGraph,
    structure: PackJson,
    flows: PackJson,
    plan_uri: str | None = None,
    graph_uri: str | None = None,
) -> BuildingFlows:
    """The plan's load path, walking routes and dependencies."""
    s = settings(structure, flows)
    f = _Flows(plan, graph, s)
    f.load_path()
    st = f.st
    walls = {w.id: w for w in f.walls}
    members: list[Member] = []
    loads: list[ComponentLoad] = []
    wall_sources = {w.id: w.sources for w in plan.walls}
    for wid, own in ((k, v) for k, v in st.own.items() if k in walls):
        total = own + st.received.get(wid, 0.0)
        per_m = total / (axis(walls[wid]).length / 1000)
        loads.append(
            ComponentLoad(
                component=wid,
                own_kN=_r(own, 3),
                received_kN=_r(st.received.get(wid, 0.0), 3),
                total_kN=_r(total, 3),
                kN_per_m=_r(per_m, 3),
            )
        )
    for b in st.beams:
        b.load = st.received.get(b.id, 0.0)
        length = math.dist(b.p0, b.p1)
        members.append(
            Member(
                id=b.id,
                kind="beam",
                name=f"Beam {b.id}",
                level=b.level,
                points=[b.p0, b.p1],
                host=b.host,
                reason=b.reason,
                attributes={"length_mm": _r(length, 1), "load_kN": _r(b.load, 3)},
            )
        )
        loads.append(
            ComponentLoad(
                component=b.id,
                own_kN=0.0,
                received_kN=_r(b.load, 3),
                total_kN=_r(b.load, 3),
                kN_per_m=_r(b.load / (length / 1000), 3) if length else None,
            )
        )
    for c in st.columns:
        load = st.received.get(c.id, 0.0)
        members.append(
            Member(
                id=c.id,
                kind="column",
                name=f"Column {c.id}",
                level=c.level,
                points=[c.at],
                reason=c.reason,
                attributes={"load_kN": _r(load, 3)},
            )
        )
        loads.append(ComponentLoad(component=c.id, own_kN=0.0, received_kN=_r(load, 3), total_kN=_r(load, 3)))
    ground = min(f.levels, default=0)
    for w in f.by_level.get(ground, []):
        fid = f"F.{w.id}"
        load = st.received.get(fid, 0.0)
        length = axis(w).length
        members.append(
            Member(
                id=fid,
                kind="strip_foundation",
                name=f"Strip foundation under {w.id}",
                level=ground,
                points=list(_wall_line(w)),
                host=w.id,
                reason=f"ground-floor wall {w.id} needs a foundation",
                attributes={
                    "length_mm": _r(length, 1),
                    "width_mm": _r(w.thickness + 2 * s.strip_projection, 1),
                    "load_kN": _r(load, 3),
                    "kN_per_m": _r(load / (length / 1000), 3),
                },
                sources=wall_sources.get(w.id, []),
            )
        )
        loads.append(
            ComponentLoad(
                component=fid,
                own_kN=0.0,
                received_kN=_r(load, 3),
                total_kN=_r(load, 3),
                kN_per_m=_r(load / (length / 1000), 3),
            )
        )
    for pid, at, load in st.pads:
        members.append(
            Member(
                id=pid,
                kind="pad_foundation",
                name=f"Pad foundation {pid}",
                level=ground,
                points=[at],
                reason="a column reaches the ground here",
                attributes={"width_mm": s.pad_size, "load_kN": _r(load, 3)},
            )
        )
        loads.append(ComponentLoad(component=pid, own_kN=0.0, received_kN=_r(load, 3), total_kN=_r(load, 3)))
    lintels: list[Member] = []
    line_load = {ld.component: ld.kN_per_m or 0.0 for ld in loads}
    for o in plan.openings:
        host = walls.get(o.wall)
        if host is None:
            continue
        a = axis(host)
        half = o.width / 2 + s.lintel_bearing
        lintels.append(
            Member(
                id=f"{o.id}.LT",
                kind="lintel",
                name=f"Lintel over {o.id}",
                level=host.level,
                points=[a.at(o.offset - half), a.at(o.offset + half)],
                host=o.id,
                reason=f"opening {o.id} in wall {host.id} needs a lintel to carry the wall over it",
                attributes={
                    "length_mm": _r(2 * half, 1),
                    "bearing_mm": s.lintel_bearing,
                    "load_kN": _r(line_load.get(host.id, 0.0) * o.width / 1000, 3),
                },
                sources=o.sources,
            )
        )
    members += lintels
    for slab_id, own in ((k, v) for k, v in st.own.items() if k not in walls):
        loads.append(
            ComponentLoad(component=slab_id, own_kN=_r(own, 3), received_kN=0.0, total_kN=_r(own, 3))
        )
    applied = sum(st.own.values())
    found = sum(
        st.received.get(m.id, 0.0) for m in members if m.kind in ("strip_foundation", "pad_foundation")
    )
    ground_slab = sum(p.load_kN for p in f.panels if p.to == "ground")
    balance = LoadBalance(
        applied_kN=_r(applied, 3),
        foundations_kN=_r(found, 3),
        ground_slab_kN=_r(ground_slab, 3),
        difference_kN=_r(applied - found, 3),
    )
    if abs(applied - found) > 1e-6 * max(1.0, applied):
        st.issues.append(
            FlowIssue(
                code="LOAD_IMBALANCE",
                component="building",
                message=f"{applied:.1f} kN applied but {found:.1f} kN reaches the foundations",
            )
        )
    routes, use = f.routes()
    deps = _dependencies(graph, st.transfers, routes, lintels)
    return BuildingFlows(
        plan_uri=plan_uri,
        graph_uri=graph_uri,
        members=members,
        panels=f.panels,
        loads=sorted(loads, key=lambda ld: ld.component),
        transfers=st.transfers,
        balance=balance,
        routes=routes,
        door_use=use,
        dependencies=deps,
        impact=impact(deps),
        issues=st.issues,
        assumptions=ASSUMPTIONS,
        sources=[structure.locator("concrete,loads_kN_m2"), flows.locator()],
    )


def summary(flows: BuildingFlows) -> dict:
    kinds: dict[str, int] = defaultdict(int)
    for m in flows.members:
        kinds[m.kind] += 1
    return {
        "members": dict(kinds),
        "foundations_kN": flows.balance.foundations_kN,
        "balance_kN": flows.balance.difference_kN,
        "routes": len(flows.routes),
        "longest_route_m": max((r.distance_m for r in flows.routes), default=0.0),
        "dependencies": len(flows.dependencies),
        "issues": len(flows.issues),
    }
