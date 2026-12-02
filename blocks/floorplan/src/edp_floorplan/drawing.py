"""The plan as a dimensioned DXF drawing (ezdxf, MIT): one plan per level, side by side.

Layers follow common architectural naming (walls, doors, glazing, room names, dimensions, title);
the drawing is in millimetres (``$INSUNITS`` 4). Every element's entity handles are returned, so a
plan element can be traced to the drawing and back (plan principle 1).
"""

import io
import math

import ezdxf
from ezdxf.document import Drawing
from ezdxf.layouts import Modelspace

from edp_contracts.artifacts.floor_plan import FloorPlan, Opening, Point, Room, Wall
from edp_floorplan.geometry import axis, centroid, openings_by_wall, solid_runs

LEVEL_GAP = 4000.0  # mm between the plans of two levels on the sheet (layout only)
LAYERS = {
    "A-WALL": 7,
    "A-DOOR": 3,
    "A-GLAZ": 5,
    "A-AREA-IDEN": 2,
    "A-ANNO-DIMS": 1,
    "A-ANNO-TTLB": 7,
}
TEXT_HEIGHT = 200.0


def write_dxf(plan: FloorPlan) -> tuple[bytes, dict[str, list[str]]]:
    """The DXF bytes and, per plan element id, the handles of the entities that draw it."""
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4  # millimetres
    for name, colour in LAYERS.items():
        doc.layers.add(name, color=colour)
    msp = doc.modelspace()
    handles: dict[str, list[str]] = {}
    width, depth = plan.footprint
    by_wall = openings_by_wall(plan)
    for level in plan.levels:
        dx = level.index * (width + LEVEL_GAP)
        walls = [w for w in plan.walls if w.level == level.index]
        for w in walls:
            handles[w.id] = _wall(msp, w, by_wall.get(w.id, []), dx)
        rooms = {r.id: r for r in plan.rooms if r.level == level.index}
        for w in walls:
            for o in by_wall.get(w.id, []):
                handles[o.id] = _opening(msp, w, o, dx, rooms)
        for r in rooms.values():
            cx, cy = centroid(r.polygon)
            text = msp.add_mtext(
                f"{r.name}\\P{r.area_m2:.1f} m²",
                dxfattribs={"layer": "A-AREA-IDEN", "char_height": TEXT_HEIGHT, "insert": (cx + dx, cy)},
            )
            text.dxf.attachment_point = 5  # middle centre
            handles[r.id] = [text.dxf.handle]
        handles[f"L{level.index}.DIMS"] = _dimensions(doc, msp, plan, level.index, dx)
        title = msp.add_text(
            f"{plan.name} - {level.name}",
            dxfattribs={"layer": "A-ANNO-TTLB", "height": TEXT_HEIGHT * 1.5, "insert": (dx, -2600.0)},
        )
        handles[f"L{level.index}.TITLE"] = [title.dxf.handle]
    out = io.StringIO()
    doc.write(out)
    return out.getvalue().encode("utf-8"), handles


def _shift(p: Point, dx: float) -> tuple[float, float]:
    return p[0] + dx, p[1]


def _wall(msp: Modelspace, w: Wall, openings: list[Opening], dx: float) -> list[str]:
    a = axis(w)
    t = w.thickness / 2
    out = []
    for u0, u1 in solid_runs(w, openings):
        pts = [
            _shift(a.at(u0, -t), dx),
            _shift(a.at(u1, -t), dx),
            _shift(a.at(u1, t), dx),
            _shift(a.at(u0, t), dx),
        ]
        line = msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": "A-WALL"})
        hatch = msp.add_hatch(color=8, dxfattribs={"layer": "A-WALL"})
        hatch.paths.add_polyline_path(pts, is_closed=True)
        out += [line.dxf.handle, hatch.dxf.handle]
    return out


def _opening(msp: Modelspace, w: Wall, o: Opening, dx: float, rooms: dict[str, Room]) -> list[str]:
    a = axis(w)
    t = w.thickness / 2
    u0, u1 = o.offset - o.width / 2, o.offset + o.width / 2
    out = []
    if o.kind == "window":
        for v in (-t, -t / 3, t / 3, t):
            line = msp.add_line(
                _shift(a.at(u0, v), dx), _shift(a.at(u1, v), dx), dxfattribs={"layer": "A-GLAZ"}
            )
            out.append(line.dxf.handle)
        return out
    # Door: the leaf open at 90 degrees into the room it serves, and its swing.
    room = rooms.get(o.connects[0]) if o.connects else None
    side = 1.0
    if room is not None:
        cx, cy = centroid(room.polygon)
        mx, my = a.at(o.offset)
        side = 1.0 if (cx - mx) * a.normal[0] + (cy - my) * a.normal[1] > 0 else -1.0
    face = t * side
    hinge = a.at(u0, face)
    tip = a.at(u0, face + side * o.width)
    leaf = msp.add_line(_shift(hinge, dx), _shift(tip, dx), dxfattribs={"layer": "A-DOOR"})
    start = math.degrees(math.atan2(tip[1] - hinge[1], tip[0] - hinge[0]))
    closed = a.at(u1, face)
    end = math.degrees(math.atan2(closed[1] - hinge[1], closed[0] - hinge[0]))
    if side < 0:
        start, end = end, start
    if (end - start) % 360 > 180:
        start, end = end, start
    arc = msp.add_arc(_shift(hinge, dx), o.width, start, end, dxfattribs={"layer": "A-DOOR"})
    out += [leaf.dxf.handle, arc.dxf.handle]
    # Jamb lines across the wall.
    jamb0 = msp.add_line(_shift(a.at(u0, -t), dx), _shift(a.at(u0, t), dx), dxfattribs={"layer": "A-DOOR"})
    jamb1 = msp.add_line(_shift(a.at(u1, -t), dx), _shift(a.at(u1, t), dx), dxfattribs={"layer": "A-DOOR"})
    out += [jamb0.dxf.handle, jamb1.dxf.handle]
    return out


def _dimensions(doc: Drawing, msp: Modelspace, plan: FloorPlan, level: int, dx: float) -> list[str]:
    """Overall width and depth, and each room's clear width along the south and north outside walls."""
    width, depth = plan.footprint
    attrs = {"layer": "A-ANNO-DIMS"}
    style = {"dimtxt": TEXT_HEIGHT, "dimasz": TEXT_HEIGHT * 0.8, "dimexo": 100.0, "dimdec": 0}
    out = []

    def dim(p1: Point, p2: Point, base: Point, angle: float) -> None:
        d = msp.add_linear_dim(
            base=_shift(base, dx),
            p1=_shift(p1, dx),
            p2=_shift(p2, dx),
            angle=angle,
            dimstyle="EZDXF",
            override=style,
            dxfattribs=attrs,
        )
        d.render()
        out.append(d.dimension.dxf.handle)

    dim((0.0, 0.0), (width, 0.0), (0.0, -1800.0), 0)
    dim((0.0, 0.0), (0.0, depth), (-1800.0, 0.0), 90)
    rooms = [r for r in plan.rooms if r.level == level]
    walls = {w.id: w for w in plan.walls if w.level == level}
    te = max((w.thickness for w in walls.values() if w.exterior), default=0.0)
    for r in rooms:
        xs = [p[0] for p in r.polygon]
        ys = [p[1] for p in r.polygon]
        if abs(min(ys) - te) < 1:
            dim((min(xs), min(ys)), (max(xs), min(ys)), (0.0, -900.0), 0)
        elif abs(max(ys) - (depth - te)) < 1:
            dim((min(xs), max(ys)), (max(xs), max(ys)), (0.0, depth + 900.0), 0)
    return out
