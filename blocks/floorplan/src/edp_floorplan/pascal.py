"""The floor plan as a Pascal Editor scene, and Pascal's own checks on it (stage D8, OD-91).

Pascal Editor (https://github.com/pascalorg/editor, MIT, (c) Pascal Group Inc. and contributors) models a
building as flat scene nodes: site, building, levels, and on each level walls with their doors and windows,
slabs, rooms (zones), stairs, beams and columns; metres, Y up, plan points ``[x, z]``. ``scene`` writes our
plan that way: geometry is mapped, nothing is decided here. Every node carries our element's id in
``metadata.edp``, so what Pascal reports, and what a person edits in Pascal's editor, comes back to our
plan.

``Pascal`` runs the adapter in ``pascal/`` (Node, on ``@pascal-app/core``): Pascal's schema, stair sizing
and measurement (risers, goings, comfort, headroom), the opening a stair needs in the floor above, and the
checks Pascal does not make and a plan needs (rooms over rooms, clear heights, heads under beams)."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from edp_contracts.artifacts.building_flows import BuildingFlows
from edp_contracts.artifacts.floor_plan import FloorPlan, Point, Room

PASCAL_CORE = "1.1.6"
REPO = Path(__file__).resolve().parents[4]


def _xz(p: Point) -> list[float]:
    """Our plan point (mm, x east, y north) as Pascal's (m, x east, z south: north is -z)."""
    return [round(p[0] / 1000, 4), round(-p[1] / 1000, 4)]


def _ring(poly: list[Point]) -> list[list[float]]:
    return [_xz(p) for p in poly]


def _id(prefix: str, ours: str) -> str:
    return f"{prefix}_{''.join(c if c.isalnum() or c in '.-' else '-' for c in ours)}"


def _bbox(poly: list[Point]) -> tuple[float, float, float, float]:
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _door_centre(plan: FloorPlan, room: Room) -> Point | None:
    walls = {w.id: w for w in plan.walls}
    for o in sorted(plan.openings, key=lambda o: o.id):
        if o.kind in ("door", "entrance") and room.id in o.connects and o.wall in walls:
            w = walls[o.wall]
            t = o.offset / (math.dist(w.start, w.end) or 1.0)
            return (w.start[0] + t * (w.end[0] - w.start[0]), w.start[1] + t * (w.end[1] - w.start[1]))
    return None


def _doors_into(plan: FloorPlan, room: Room, level: int, step_mm: float = 400) -> list[list[float]]:
    """Where a person stands just inside ``room``'s outline on ``level``, one step in from each door in its
    walls (Pascal's plan points): the floor a stair's opening there must leave."""
    xs = [p[0] for p in room.polygon]
    ys = [p[1] for p in room.polygon]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    walls = {w.id: w for w in plan.walls}
    out = []
    for o in plan.openings:
        if o.level != level or o.kind == "window" or o.wall not in walls:
            continue
        (ax, ay), (bx, by) = walls[o.wall].start, walls[o.wall].end
        length = math.dist((ax, ay), (bx, by)) or 1.0
        cx, cy = ax + (bx - ax) * o.offset / length, ay + (by - ay) * o.offset / length
        reach = walls[o.wall].thickness
        if not (x0 - reach <= cx <= x1 + reach and y0 - reach <= cy <= y1 + reach):
            continue
        px = min(max(cx, x0 + step_mm), x1 - step_mm)
        py = min(max(cy, y0 + step_mm), y1 - step_mm)
        out.append(_xz((px, py)))
    return out


def flight_line(plan: FloorPlan, room: Room, landing: float) -> tuple[Point, Point]:
    """Where a stair room's stair starts and which way it rises (mm): on the room's centreline along its long
    side, a landing's depth in from the end nearer its door. Pascal's stair preset then shapes the flights."""
    x0, y0, x1, y1 = _bbox(room.polygon)
    door = _door_centre(plan, room)
    along_x = x1 - x0 >= y1 - y0
    lo, hi = (x0, x1) if along_x else (y0, y1)
    mid = ((y0 + y1) / 2) if along_x else ((x0 + x1) / 2)
    d = None if door is None else (door[0] if along_x else door[1])
    a, b = (lo + landing, hi) if d is None or abs(d - lo) <= abs(d - hi) else (hi - landing, lo)
    return ((a, mid), (b, mid)) if along_x else ((mid, a), (mid, b))


def scene(
    plan: FloorPlan,
    room_types: dict[str, dict[str, Any]],
    flows: BuildingFlows | None = None,
    beam_depth_mm: float = 400.0,
    stair_steps: dict[str, int] | None = None,
    stair_width_mm: float = 1100.0,
    stair_landing_mm: float = 1100.0,
    stair_flights: int = 2,
    stair_targets: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Pascal scene nodes for ``plan``. ``room_types``: the rule base's room types (wet, habitable);
    ``stair_steps``: risers per stair room (else Pascal's sizing); ``stair_targets``: Pascal's stair design
    targets (the pack's ``space.json``); ``flows``: beams and columns to add."""
    nodes: list[dict[str, Any]] = []
    site, building = "site_plan", "building_plan"
    levels = sorted(plan.levels, key=lambda lv: lv.index)
    lv_ids = {lv.index: _id("level", f"L{lv.index}") for lv in levels}
    children: dict[str, list[str]] = {i: [] for i in lv_ids.values()}
    nodes.append({"id": site, "type": "site", "parentId": None, "children": [building], "name": plan.name})
    nodes.append(
        {
            "id": building,
            "type": "building",
            "parentId": site,
            "children": list(lv_ids.values()),
            "name": plan.name,
        }
    )
    for lv in levels:
        nodes.append(
            {
                "id": lv_ids[lv.index], "type": "level", "parentId": building, "level": lv.index,
                "name": lv.name, "height": lv.height / 1000, "children": children[lv_ids[lv.index]],
                "metadata": {"edp": {"id": f"L{lv.index}"}},
            }
        )  # fmt: skip
    top = levels[-1].index if levels else 0
    if any(sl.level > top for sl in plan.slabs):
        # The roof slab stands on a level of its own above the top storey, as Pascal stacks a building; a
        # support level, not a storey (no stair need reach it).
        roof_id = _id("level", "ROOF")
        lv_ids[top + 1] = roof_id
        children[roof_id] = []
        nodes[1]["children"].append(roof_id)
        nodes.append(
            {"id": roof_id, "type": "level", "parentId": building, "level": top + 1, "name": "Roof",
             "height": 0.0, "children": children[roof_id],
             "metadata": {"role": "support", "edp": {"id": "ROOF", "roof": True}}}
        )  # fmt: skip
    for sl in sorted(plan.slabs, key=lambda s: s.level):
        roof = sl.level > top
        host = lv_ids[sl.level]
        nid = _id("slab", sl.id)
        children[host].append(nid)
        nodes.append(
            {
                "id": nid, "type": "slab", "parentId": host, "polygon": _ring(sl.polygon),
                "holes": [], "thickness": sl.thickness / 1000,
                "elevation": 0.0,
                # Pascal cuts each stair's opening by its own rule; the plan's holes are what it is held to.
                "metadata": {"edp": {"id": sl.id, "roof": roof, "over": top if roof else None,
                                     "planned_holes": [_ring(h) for h in sl.holes]}},
            }
        )  # fmt: skip
    openings_on: dict[str, list] = {}
    for o in plan.openings:
        openings_on.setdefault(o.wall, []).append(o)
    for w in sorted(plan.walls, key=lambda w: w.id):
        host = lv_ids[w.level]
        wid = _id("wall", w.id)
        kids = []
        for o in sorted(openings_on.get(w.id, []), key=lambda o: o.id):
            oid = _id("door" if o.kind != "window" else "window", o.id)
            kids.append(oid)
            centre = (o.sill + o.height / 2) / 1000
            node: dict[str, Any] = {
                "id": oid, "type": "door" if o.kind != "window" else "window", "parentId": wid, "wallId": wid,
                "position": [round(o.offset / 1000, 4), round(centre, 4), 0], "width": o.width / 1000,
                "height": o.height / 1000,
                "metadata": {"edp": {"id": o.id, "kind": o.kind, "connects": o.connects}},
            }  # fmt: skip
            nodes.append(node)
        children[host].append(wid)
        side = "exterior" if w.exterior else "interior"
        nodes.append(
            {
                "id": wid, "type": "wall", "parentId": host, "start": _xz(w.start), "end": _xz(w.end),
                "thickness": w.thickness / 1000, "height": w.height / 1000, "children": kids,
                "frontSide": side, "backSide": "interior",
                "metadata": {"edp": {"id": w.id, "exterior": w.exterior, "spaces": w.spaces}},
            }
        )  # fmt: skip
    lv_by = {lv.index: lv for lv in levels}
    for r in sorted(plan.rooms, key=lambda r: (r.level, r.id)):
        host = lv_ids[r.level]
        zid = _id("zone", r.id)
        children[host].append(zid)
        kind = room_types.get(r.type, {})
        nodes.append(
            {
                "id": zid, "type": "zone", "parentId": host, "name": r.name, "polygon": _ring(r.polygon),
                "spaceRole": "room", "roomNumber": r.id[:32], "occupancy": r.type,
                "metadata": {"edp": {"id": r.id, "room": r.id, "type": r.type, "level": r.level,
                                     "wet": bool(kind.get("wet")), "habitable": bool(kind.get("habitable"))}},
            }
        )  # fmt: skip
        # Each room's ceiling: the underside of the floor over it (Pascal's default when no height is given),
        # cut where a stair climbs through.
        cid = _id("ceiling", r.id)
        children[host].append(cid)
        nodes.append(
            {"id": cid, "type": "ceiling", "parentId": host, "zoneId": zid, "polygon": _ring(r.polygon),
             "metadata": {"edp": {"id": r.id, "room": r.id}}}
        )  # fmt: skip
        if r.type == "stair" and r.level + 1 in lv_by:
            bottom, top_pt = flight_line(plan, r, stair_landing_mm)
            width = stair_width_mm
            rise = lv_by[r.level + 1].elevation - lv_by[r.level].elevation
            riser = 1000 * (stair_targets or {}).get("maxRiserHeight", 0.18)
            steps = (stair_steps or {}).get(r.id, max(2, math.ceil(rise / riser - 1e-9)))
            (bx, bz), (tx, tz) = _xz(bottom), _xz(top_pt)
            sid, gid = _id("stair", r.id), _id("sseg", r.id)
            children[host].append(sid)
            nodes.append(
                {
                    "id": sid, "type": "stair", "parentId": host, "position": [bx, 0, bz],
                    "rotation": math.atan2(tx - bx, tz - bz), "width": width / 1000, "stepCount": steps,
                    "fromLevelId": host, "toLevelId": lv_ids[r.level + 1], "slabOpeningMode": "destination",
                    "children": [gid],
                    **({"designTargets": stair_targets} if stair_targets else {}),
                    # The adapter shapes the stair with Pascal's preset (U-shaped: two flights) in the room.
                    "metadata": {"edp": {"id": r.id, "room": r.id, "room_ring": _ring(r.polygon),
                                         "flights": stair_flights, "landing": stair_landing_mm / 1000,
                                         "doors_above": _doors_into(plan, r, r.level + 1)}},
                }
            )  # fmt: skip
            nodes.append(
                {
                    "id": gid, "type": "stair-segment", "parentId": sid, "segmentType": "stair",
                    "width": width / 1000, "length": math.dist(bottom, top_pt) / 1000, "height": rise / 1000,
                    "stepCount": steps, "metadata": {"edp": {"id": r.id}},
                }
            )  # fmt: skip
    if flows is not None:
        slab_t = {sl.level: sl.thickness for sl in plan.slabs}
        for m in sorted(flows.members, key=lambda m: m.id):
            if m.level is None or m.level not in lv_ids:
                continue
            host = lv_ids[m.level]
            under = (lv_by[m.level].height - slab_t.get(m.level + 1, 0.0)) / 1000
            if m.kind == "beam" and len(m.points) == 2:
                bid = _id("beam", m.id)
                children[host].append(bid)
                nodes.append(
                    {
                        "id": bid, "type": "beam", "parentId": host, "start": _xz(m.points[0]),
                        "end": _xz(m.points[1]), "width": 0.2, "depth": beam_depth_mm / 1000,
                        "placement": "dropped", "topElevation": round(under, 4),
                        "metadata": {"edp": {"id": m.id, "name": m.name, "host": m.host}},
                    }
                )  # fmt: skip
            elif m.kind == "column" and len(m.points) == 1:
                cid = _id("column", m.id)
                children[host].append(cid)
                x, z = _xz(m.points[0])
                nodes.append(
                    {
                        "id": cid, "type": "column", "parentId": host, "position": [x, 0, z], "role": "post",
                        "crossSection": "square", "width": 0.3, "depth": 0.3, "height": round(under, 4),
                        "metadata": {"edp": {"id": m.id, "name": m.name, "host": m.host}},
                    }
                )  # fmt: skip
    return nodes


# --- the adapter -------------------------------------------------------------------------------------


class PascalUnavailable(RuntimeError):
    """Node.js or the adapter's packages are missing."""


def node_executable() -> str | None:
    return os.environ.get("EDP_NODE") or shutil.which("node")


def adapter_dir() -> Path:
    return Path(os.environ.get("EDP_PASCAL_DIR") or REPO / "pascal")


def available() -> bool:
    d = adapter_dir()
    return node_executable() is not None and (d / "dist" / "service.mjs").is_file()


class Pascal:
    """One long-lived adapter process (Node loads Pascal's core once, about a second); one JSON line per
    request. Thread-safe; ``close`` ends the process."""

    def __init__(self) -> None:
        node = node_executable()
        if node is None or not available():
            raise PascalUnavailable(
                "Pascal's checks need Node.js, and 'npm install' then 'npm run build' in pascal/ "
                "(stage D8, OD-91)"
            )
        self._proc = subprocess.Popen(
            [node, str(adapter_dir() / "dist" / "service.mjs")],
            cwd=adapter_dir(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._lock = threading.Lock()
        self._n = 0

    def call(self, op: str, **body: Any) -> Any:
        with self._lock:
            assert self._proc.stdin is not None and self._proc.stdout is not None
            self._n += 1
            self._proc.stdin.write(json.dumps({"id": self._n, "op": op, **body}) + "\n")
            self._proc.stdin.flush()
            line = self._proc.stdout.readline()
        if not line:
            raise PascalUnavailable("the Pascal adapter stopped")
        reply = json.loads(line)
        if not reply.get("ok"):
            raise RuntimeError(f"Pascal adapter: {reply.get('error')}")
        return reply["result"]

    def close(self) -> None:
        if self._proc.poll() is None:
            self._proc.stdin.close()  # type: ignore[union-attr]
            self._proc.wait(timeout=10)


_shared: Pascal | None = None
_shared_lock = threading.Lock()


def shared() -> Pascal:
    """The process-wide adapter, started on first use."""
    global _shared
    with _shared_lock:
        if _shared is None or _shared._proc.poll() is not None:
            _shared = Pascal()
        return _shared
