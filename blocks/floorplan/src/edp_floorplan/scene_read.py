"""A Pascal scene read back into a floor plan (stage D9, OD-92): the round trip of editing in 3D.

The forward pass is ``edp_floorplan.pascal.scene``; this is its inverse. The scene is the one Pascal Editor
saves (its ``SceneGraph``: flat nodes in metres, Y up, plan points ``[x, z]`` with north at -z). What the
platform wrote keeps its ids (``metadata.edp.id``); anything the person added in the editor gets a new id.

Pascal's editor keeps rooms in step with walls as they move (its space detection), so a room is read from its
zone's outline. What the plan derives from geometry is worked out again here, as the layout does: which rooms
a wall bounds, which rooms a door joins, which walls are outside walls, the slab holes over stairs and the
footprint. What cannot be read is a ``SceneError``; what reads but looks wrong is a flag for review.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, get_args

from edp_contracts import Flag, SourceLocator
from edp_contracts.artifacts.floor_plan import (
    FloorPlan,
    Level,
    Opening,
    Point,
    Room,
    RoomType,
    Slab,
    Wall,
)
from edp_floorplan.plangeom import ccw, polygon_area

ROOM_TYPES = set(get_args(RoomType))
EDGE_TOLERANCE_MM = 60.0  # how far a room's edge may lie from a wall face and still be bounded by it
# A room edge this close to a wall's centreline is drawn to the centreline (Pascal's space detection).
CENTRELINE_TOLERANCE_MM = 5.0


class SceneError(ValueError):
    """The scene cannot be read as a floor plan."""


@dataclass
class SceneReading:
    plan: FloorPlan
    flags: list[Flag] = field(default_factory=list)
    added: list[str] = field(default_factory=list)  # plan ids of elements the person added
    removed: list[str] = field(default_factory=list)  # plan ids of the base plan's elements no longer there


def _mm(p: list[float] | tuple[float, ...]) -> Point:
    """Pascal's plan point (m, x east, z south) as ours (mm, x east, y north)."""
    return (round(p[0] * 1000, 1), round(-p[1] * 1000, 1))


def _area(poly: list[Point]) -> float:
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1], strict=True)) / 2


def _ccw(poly: list[Point]) -> list[Point]:
    out = [p for i, p in enumerate(poly) if i == 0 or p != poly[i - 1]]
    if len(out) > 1 and out[0] == out[-1]:
        out.pop()
    return out if _area(out) >= 0 else list(reversed(out))


def _seg_dist(p: Point, a: Point, b: Point) -> tuple[float, float]:
    """Distance from ``p`` to segment ``ab`` and where along it (0 to 1) the nearest point lies."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = 0.0 if n == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy)), t


def _edge_on_wall(a: Point, b: Point, w: Wall) -> float:
    """Length (mm) of room edge ``ab`` that runs along wall ``w`` (on either face)."""
    wx, wy = w.end[0] - w.start[0], w.end[1] - w.start[1]
    wl = math.hypot(wx, wy)
    ex, ey = b[0] - a[0], b[1] - a[1]
    el = math.hypot(ex, ey)
    if wl == 0 or el == 0 or abs(wx * ey - wy * ex) / (wl * el) > 0.02:  # not parallel
        return 0.0
    reach = w.thickness / 2 + EDGE_TOLERANCE_MM
    da, ta = _seg_dist(a, w.start, w.end)
    db, tb = _seg_dist(b, w.start, w.end)
    # Both ends of the edge must sit off the wall's centreline by about half its thickness.
    off = lambda p: abs((p[0] - w.start[0]) * wy - (p[1] - w.start[1]) * wx) / wl  # noqa: E731
    if off(a) > reach or off(b) > reach:
        return 0.0
    # The overlap of the edge with the wall, along the wall.
    ua = ((a[0] - w.start[0]) * wx + (a[1] - w.start[1]) * wy) / wl
    ub = ((b[0] - w.start[0]) * wx + (b[1] - w.start[1]) * wy) / wl
    lo, hi = max(0.0, min(ua, ub)), min(wl, max(ua, ub))
    del da, ta, db, tb
    return max(0.0, hi - lo)


def _on_centreline(a: Point, b: Point, w: Wall) -> bool:
    """Whether room edge ``ab`` lies along wall ``w``'s centreline (not one of its faces)."""
    wx, wy = w.end[0] - w.start[0], w.end[1] - w.start[1]
    wl = math.hypot(wx, wy)
    el = math.dist(a, b)
    if wl == 0 or el == 0 or w.thickness <= 2 * CENTRELINE_TOLERANCE_MM:
        return False
    if abs(wx * (b[1] - a[1]) - wy * (b[0] - a[0])) / (wl * el) > 0.02:  # not parallel
        return False
    off = lambda p: abs((p[0] - w.start[0]) * wy - (p[1] - w.start[1]) * wx) / wl  # noqa: E731
    if off(a) > CENTRELINE_TOLERANCE_MM or off(b) > CENTRELINE_TOLERANCE_MM:
        return False
    ua = ((a[0] - w.start[0]) * wx + (a[1] - w.start[1]) * wy) / wl
    ub = ((b[0] - w.start[0]) * wx + (b[1] - w.start[1]) * wy) / wl
    return min(wl, max(ua, ub)) - max(0.0, min(ua, ub)) > CENTRELINE_TOLERANCE_MM


def _to_faces(poly: list[Point], walls: list[Wall]) -> list[Point]:
    """A room outline measured to the walls' faces. Pascal's editor finds rooms again from the walls whenever
    they change (its space detection) and draws each to the walls' centrelines; the plan measures a room to
    the faces of its walls (its clear floor). Each edge on a wall's centreline moves in by half that wall's
    thickness; an edge already on a face stays."""
    n = len(poly)
    lines: list[tuple[Point, Point]] = []  # each edge as (point on it, unit direction), moved in as needed
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        el = math.dist(a, b) or 1.0
        d = ((b[0] - a[0]) / el, (b[1] - a[1]) / el)
        inset = next((w.thickness / 2 for w in walls if _on_centreline(a, b, w)), 0.0)
        # The room is on the left of a counter-clockwise outline's edges.
        lines.append(((a[0] - d[1] * inset, a[1] + d[0] * inset), d))
    out: list[Point] = []
    for i in range(n):
        (p1, d1), (p2, d2) = lines[i - 1], lines[i]
        cross = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(cross) < 1e-9:  # a straight run: the vertex moves onto this edge's line
            v = poly[i]
            t = (v[0] - p2[0]) * d2[0] + (v[1] - p2[1]) * d2[1]
            out.append((round(p2[0] + t * d2[0], 1), round(p2[1] + t * d2[1], 1)))
            continue
        t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / cross
        out.append((round(p1[0] + t * d1[0], 1), round(p1[1] + t * d1[1], 1)))
    return out


def _room_edges(r: Room) -> list[tuple[Point, Point]]:
    return list(zip(r.polygon, r.polygon[1:] + r.polygon[:1], strict=True))


def _point_on_wall(w: Wall, offset: float) -> Point:
    length = math.dist(w.start, w.end) or 1.0
    t = offset / length
    return (w.start[0] + t * (w.end[0] - w.start[0]), w.start[1] + t * (w.end[1] - w.start[1]))


def _near_room(p: Point, r: Room, reach: float) -> bool:
    return any(_seg_dist(p, a, b)[0] <= reach for a, b in _room_edges(r))


def _edp(node: dict[str, Any]) -> dict[str, Any]:
    meta = node.get("metadata") or {}
    return meta.get("edp") or {} if isinstance(meta, dict) else {}


def nodes_of(scene: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The nodes of a scene graph (``{"nodes": {...}}``) or of a node list."""
    if isinstance(scene, list):
        return scene
    nodes = scene.get("nodes")
    if isinstance(nodes, dict):
        return list(nodes.values())
    if isinstance(nodes, list):
        return nodes
    raise SceneError("not a Pascal scene: no nodes")


def scene_digest(scene: dict[str, Any] | list[dict[str, Any]]) -> str:
    nodes = sorted(nodes_of(scene), key=lambda n: str(n.get("id")))
    return hashlib.sha256(json.dumps(nodes, sort_keys=True, default=str).encode()).hexdigest()


def read_scene(
    scene: dict[str, Any] | list[dict[str, Any]],
    base: FloorPlan | None = None,
    version: str = "edited",
    reading: Any = None,
) -> SceneReading:
    """The floor plan in ``scene``. ``base``: the plan the scene was made from (names, target areas, room
    links and the brief are kept from it; what is gone from it is listed). ``reading``: the pack's
    ``reading.json``, whose words name a room's type from its name when the scene does not carry it (a
    scene from an IFC file)."""
    nodes = nodes_of(scene)
    by_id = {str(n.get("id")): n for n in nodes if n.get("id") is not None}
    digest = scene_digest(nodes)
    flags: list[Flag] = []

    def src(handle: str) -> list[SourceLocator]:
        return [SourceLocator(file_id=digest, version=version, handle=handle, confidence=1.0)]

    def flag(code: str, handle: str, message: str) -> None:
        flags.append(Flag(code=code, severity="review", target=src(handle)[0], message=message))

    # Levels: storeys in Pascal's order; the roof is a support level of its own (metadata.role "support").
    level_nodes = [n for n in nodes if n.get("type") == "level"]
    # A level with no walls and no rooms (a roof slab's level, as an IFC file brings it back) is a support
    # level, not a storey.
    hosts = {str(n.get("parentId")) for n in nodes if n.get("type") in ("wall", "zone")}
    storeys = sorted(
        (
            n
            for n in level_nodes
            if (n.get("metadata") or {}).get("role") != "support" and str(n.get("id")) in hosts
        ),
        key=lambda n: (n.get("level", 0), str(n.get("id"))),
    )
    if not storeys:
        raise SceneError("the scene has no level")
    base_levels = {lv.index: lv for lv in base.levels} if base else {}
    elevation = base_levels[0].elevation if 0 in base_levels else 0.0
    levels: list[Level] = []
    index_of: dict[str, int] = {}
    for i, n in enumerate(storeys):
        height = float(n.get("height") or 0) * 1000
        if height <= 0:
            height = base_levels[i].height if i in base_levels else 3000.0
            flag(
                "SCENE_LEVEL_HEIGHT",
                str(n["id"]),
                f"{n.get('name') or n['id']} has no storey height in the scene: {height:g} mm assumed",
            )
        name = str(n.get("name") or (base_levels[i].name if i in base_levels else f"Level {i}"))
        levels.append(Level(index=i, name=name, elevation=round(elevation, 1), height=round(height, 1),
                            sources=src(str(n["id"]))))  # fmt: skip
        index_of[str(n["id"])] = i
        elevation += height
    top = len(levels) - 1
    for n in level_nodes:
        if str(n["id"]) not in index_of:
            index_of[str(n["id"])] = top + 1  # the roof's support level

    def level_of(n: dict[str, Any]) -> int | None:
        seen: set[str] = set()
        cur: dict[str, Any] | None = n
        while cur is not None and str(cur.get("id")) not in seen:
            seen.add(str(cur.get("id")))
            if cur.get("type") == "level":
                return index_of.get(str(cur["id"]))
            parent = cur.get("parentId")
            cur = by_id.get(str(parent)) if parent is not None else None
        return None

    used: set[str] = set()
    added: list[str] = []

    def new_id(prefix: str, level: int) -> str:
        k = 1
        while f"L{level}.{prefix}{k}" in used or f"L{level}.{prefix}{k}" in base_ids:
            k += 1
        nid = f"L{level}.{prefix}{k}"
        used.add(nid)
        added.append(nid)
        return nid

    def our_id(n: dict[str, Any], prefix: str, level: int) -> str:
        oid = _edp(n).get("id")
        if isinstance(oid, str) and oid and oid not in used:
            used.add(oid)
            return oid
        return new_id(prefix, level)

    base_ids: set[str] = set()
    if base:
        base_ids = {w.id for w in base.walls} | {o.id for o in base.openings} | {r.id for r in base.rooms}
        base_ids |= {s.id for s in base.slabs}
    base_rooms = {r.id: r for r in base.rooms} if base else {}
    base_walls = {w.id: w for w in base.walls} if base else {}

    # Walls.
    walls: list[Wall] = []
    wall_of_node: dict[str, Wall] = {}
    wall_meta: dict[str, dict[str, Any]] = {}
    for n in sorted((n for n in nodes if n.get("type") == "wall"), key=lambda n: str(n["id"])):
        lv = level_of(n)
        if lv is None or lv > top:
            continue
        start, end = _mm(n.get("start") or [0, 0]), _mm(n.get("end") or [0, 0])
        if math.dist(start, end) < 1:
            continue
        wid = our_id(n, "W", lv)
        height = float(n.get("height") or 0) * 1000 or levels[lv].height
        thick = round(float(n.get("thickness") or 0.1) * 1000, 1)
        w = Wall(id=wid, level=lv, start=start, end=end, thickness=thick,
                 height=round(height, 1), exterior=False, sources=src(str(n["id"])))  # fmt: skip
        walls.append(w)
        wall_of_node[str(n["id"])] = w
        wall_meta[w.id] = _edp(n)
    # Rooms, from zones.
    rooms: list[Room] = []
    for n in sorted((n for n in nodes if n.get("type") == "zone"), key=lambda n: str(n["id"])):
        if n.get("spaceRole", "room") != "room":
            continue
        lv = level_of(n)
        if lv is None or lv > top:
            continue
        poly = _ccw([_mm(p) for p in n.get("polygon") or []])
        if len(poly) >= 3:
            poly = _ccw(_to_faces(poly, [w for w in walls if w.level == lv]))
        if len(poly) < 3 or abs(_area(poly)) < 1e4:  # under 0.01 m²
            flag(
                "SCENE_ROOM_EMPTY", str(n["id"]), f"{n.get('name') or n['id']} has no floor outline: left out"
            )
            continue
        rid = our_id(n, "R", lv)
        meta = _edp(n)
        earlier = base_rooms.get(rid)
        rtype = meta.get("type") or n.get("occupancy") or (earlier.type if earlier else None)
        if rtype not in ROOM_TYPES and reading is not None and n.get("name"):
            from edp_floorplan.read import room_type

            rtype = room_type(str(n["name"]), reading)
        if rtype not in ROOM_TYPES:
            flag(
                "SCENE_ROOM_TYPE",
                str(n["id"]),
                f"{n.get('name') or rid}: no room type the rules know ({rtype or 'none'}); read as 'other'",
            )
            rtype = "other"
        rooms.append(Room(id=rid, level=lv, name=str(n.get("name") or (earlier.name if earlier else rid)),
                          type=rtype, polygon=poly, area_m2=round(_area(poly) / 1e6, 2),
                          target_area_m2=earlier.target_area_m2 if earlier else None,
                          sources=src(str(n["id"]))))  # fmt: skip

    # Which rooms each wall bounds; a wall with a room on one side only is an outside wall.
    for w in walls:
        sides = [
            r.id
            for r in rooms
            if r.level == w.level and sum(_edge_on_wall(a, b, w) for a, b in _room_edges(r)) >= 200
        ]
        w.spaces = sides
        meta = wall_meta[w.id]
        w.exterior = bool(meta["exterior"]) if "exterior" in meta and w.id in base_walls else len(sides) <= 1

    # Openings, hosted by walls: the position along the wall is Pascal's wall-local x from the wall's start.
    openings: list[Opening] = []
    for n in sorted((n for n in nodes if n.get("type") in ("door", "window")), key=lambda n: str(n["id"])):
        host = wall_of_node.get(str(n.get("wallId") or n.get("parentId")))
        if host is None:
            flag(
                "SCENE_OPENING_UNHOSTED",
                str(n["id"]),
                f"{n['type']} {n['id']} is on no wall of a storey: left out",
            )
            continue
        pos = n.get("position") or [0, 0, 0]
        width = float(n.get("width") or 0.9) * 1000
        height = float(n.get("height") or 2.1) * 1000
        offset = float(pos[0]) * 1000
        length = math.dist(host.start, host.end)
        if offset - width / 2 < -1 or offset + width / 2 > length + 1:
            flag(
                "SCENE_OPENING_PAST_WALL",
                str(n["id"]),
                f"{n['type']} {n['id']} runs past the end of its wall {host.id}",
            )
        meta = _edp(n)
        kind = meta.get("kind") if meta.get("kind") in ("door", "entrance", "window") else None
        if kind is None:
            kind = "window" if n["type"] == "window" else ("entrance" if host.exterior else "door")
        sill = 0.0 if kind != "window" else max(0.0, float(pos[1]) * 1000 - height / 2)
        oid = our_id(n, "W" if kind == "window" else ("E" if kind == "entrance" else "D"), host.level)
        centre = _point_on_wall(host, offset)
        reach = host.thickness / 2 + EDGE_TOLERANCE_MM
        near = [r.id for r in rooms if r.id in host.spaces and _near_room(centre, r, reach)]
        connects = near if kind == "door" else near[:1]
        if kind == "door" and len(connects) < 2:
            flag(
                "SCENE_DOOR_ONE_SIDE",
                str(n["id"]),
                f"door {oid} on {host.id} opens into {len(connects)} room(s), not two",
            )
        openings.append(Opening(id=oid, level=host.level, wall=host.id, kind=kind, offset=round(offset, 1),
                                width=round(width, 1), height=round(height, 1), sill=round(sill, 1),
                                connects=connects, sources=src(str(n["id"]))))  # fmt: skip

    # Rooms whose edges lie along no wall: Pascal's rooms should follow its walls.
    for r in rooms:
        level_walls = [w for w in walls if w.level == r.level]
        free = [
            (a, b)
            for a, b in _room_edges(r)
            if math.dist(a, b) > 300
            and sum(_edge_on_wall(a, b, w) for w in level_walls) < 0.8 * math.dist(a, b)
        ]
        if free and not (base and any(o for o in base.open_links if r.id in o)):
            flags.append(Flag(code="SCENE_ROOM_OFF_WALLS", severity="review", target=r.sources[0],
                              message=f"{r.name} ({r.id}): {len(free)} edge(s) along no wall"))  # fmt: skip

    # Slabs: each storey's floor and the roof; holes over the stair rooms of the level below, as the layout
    # cuts them (Pascal cuts its own opening when the scene is analysed).
    slabs: list[Slab] = []
    for n in sorted((n for n in nodes if n.get("type") == "slab"), key=lambda n: str(n["id"])):
        lv = level_of(n)
        if lv is None:
            continue
        poly = _ccw([_mm(p) for p in n.get("polygon") or []])
        if len(poly) < 3:
            continue
        sid = _edp(n).get("id") if isinstance(_edp(n).get("id"), str) else None
        if not sid or sid in used:
            sid = f"S{lv}" if f"S{lv}" not in used else new_id("S", lv)
        used.add(sid)
        holes = [r.polygon for r in rooms if r.type == "stair" and r.level == lv - 1] if 0 < lv <= top else []
        level_top = levels[lv].elevation if lv <= top else levels[top].elevation + levels[top].height
        slabs.append(Slab(id=sid, level=lv, polygon=poly, holes=holes,
                          thickness=round(float(n.get("thickness") or 0.2) * 1000, 1),
                          top=round(level_top, 1),
                          sources=src(str(n["id"]))))  # fmt: skip

    if not walls or not rooms:
        raise SceneError("the scene has no walls or no rooms on its storeys")
    outer = [w for w in walls if w.exterior] or walls
    xs = [p[0] for w in outer for p in (w.start, w.end)]
    ys = [p[1] for w in outer for p in (w.start, w.end)]
    t = max(w.thickness for w in outer)
    footprint = (round(max(xs) - min(xs) + t, 1), round(max(ys) - min(ys) + t, 1))
    # An L-shaped plan (stage D10): the ground floor slab's outline, when it is not the footprint's rectangle.
    ground = next((s for s in slabs if s.level == 0), None)
    outline: list[Point] = []
    if ground is not None and len(ground.polygon) > 4:
        if polygon_area(ground.polygon) < footprint[0] * footprint[1] - 1e4:
            outline = ccw([(round(p[0], 1), round(p[1], 1)) for p in ground.polygon])
    ids = {r.id for r in rooms}
    plan = FloorPlan(
        name=str(next((n.get("name") for n in nodes if n.get("type") == "building" and n.get("name")), None)
                 or (base.name if base else "Floor plan")),
        footprint=footprint, outline=outline, levels=levels, walls=walls, openings=openings, rooms=rooms,
        slabs=slabs,
        brief_uri=base.brief_uri if base else None,
        open_links=[link for link in (base.open_links if base else []) if link[0] in ids and link[1] in ids],
    )  # fmt: skip
    removed = sorted(base_ids - used) if base else []
    return SceneReading(plan=plan, flags=flags, added=added, removed=removed)
