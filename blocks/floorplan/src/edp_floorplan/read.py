"""Read a floor-plan DXF into a ``floor_plan`` (floor-plan phase C; OD-79, OD-82).

What a drawing gives, and how it is read:

1. **Units** from ``$INSUNITS`` (mm, cm, m, inch, foot); without it, from the size of the drawing (flagged).
2. **Roles by layer**: walls, doors, windows, room names and titles, by the layer names in the pack's
   ``reading.json`` (case-insensitive; a layer whose name contains one of them counts too). Blocks
   (``INSERT``) are opened, and an entity on layer 0 takes the insert's layer.
3. **Levels**: separate clusters of walls on the sheet, west to east, each named by the title under it.
4. **Walls**: axis-aligned pieces, from closed outlines (thickness = the short side) or from pairs of
   parallel lines (thickness = their distance). Pieces in one line with the same thickness are joined
   across a gap that holds a door or window.
5. **Openings**: a door is an arc (radius = width) hinged at a wall's jamb; a window is a run of lines
   on a wall. Heights and sills are not on a plan: they come from ``layout.json`` and are flagged.
6. **Rooms**: walls, windows and door chords are drawn on a grid (``grid_mm``); every enclosed region
   holding a room name is a room, its outline snapped to the wall faces. A wall's or opening's sides are
   found by sampling the grid either side, which also tells outside walls and the entrance.

Every element keeps the DXF handles it was read from as source locators, so the console and the report
can point back into the drawing. Limits: axis-aligned walls only; arcs, splines and walls at an angle are
not read as walls (flagged); storey height, slab thickness, door height and window heights and sills are
assumed from the pack.
"""

import io
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import ezdxf
import numpy as np
from scipy import ndimage  # type: ignore[import-untyped]  # scipy ships no type stubs

from edp_contracts import Flag, SourceLocator
from edp_contracts.artifacts.floor_plan import FloorPlan, Level, Opening, Room, Slab, Wall
from edp_floorplan.pack import LayoutPack, PackError, PackJson
from edp_floorplan.plangeom import cells_outline, polygon_area, simplify

UNITS = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0}  # $INSUNITS -> mm
AREA_TEXT = re.compile(r"^\s*[-+]?\d+(?:[.,]\d+)?\s*(?:m²|m2|sq\.?\s*m|m\^2)?\s*$", re.IGNORECASE)


class ReadError(ValueError):
    pass


@dataclass
class Ent:
    kind: str  # line | poly | arc | text
    role: str  # wall | door | window | room | title | other
    layer: str
    handle: str
    pts: list[tuple[float, float]]
    closed: bool = False
    center: tuple[float, float] | None = None
    radius: float = 0.0
    text: str = ""
    # Where the text lies around its point: x from, x to, y from, y to (drawing units, upright text).
    span: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)


@dataclass
class Piece:
    axis: str  # "h" (along x) or "v" (along y)
    c: float  # centreline: y for h, x for v
    lo: float
    hi: float
    t: float
    handles: list[str]


@dataclass
class Gap:
    """An opening found on a wall line, before walls are joined."""

    kind: str  # door | window
    axis: str
    c: float
    lo: float
    hi: float
    handles: list[str]
    hinge: tuple[float, float] | None = None


@dataclass
class ReadResult:
    plan: FloorPlan
    flags: list[Flag]
    stats: dict[str, Any] = field(default_factory=dict)


# --- entities ---------------------------------------------------------------------------------------


def _roles(reading: PackJson) -> dict[str, list[str]]:
    layers = reading.data.get("layers")
    if not isinstance(layers, dict):
        raise PackError("reading.json has no 'layers' object")
    return {role: [str(n).upper() for n in names] for role, names in layers.items()}


PATTERN_LAYER = re.compile(r"PATT|HATCH|POCHE", re.IGNORECASE)
SCALE_TEXT = re.compile(r"\b1\s*:\s*\d+\b")


def _role(layer: str, roles: dict[str, list[str]]) -> str:
    up = layer.upper()
    if PATTERN_LAYER.search(up):
        return "other"  # hatch patterns (A-WALL-PATT) fill walls; they are not wall geometry
    for role, names in roles.items():
        if up in names:
            return role
    for role, names in roles.items():
        if any(len(n) >= 4 and n in up for n in names):
            return role
    return "other"


def _decode(data: bytes) -> str:
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _entities(doc: Any, roles: dict[str, list[str]]) -> list[Ent]:
    out: list[Ent] = []

    def add(e: Any, layer: str, handle: str) -> None:
        t = e.dxftype()
        role = _role(layer, roles)
        if t == "LINE":
            s, en = e.dxf.start, e.dxf.end
            out.append(Ent("line", role, layer, handle, [(s.x, s.y), (en.x, en.y)]))
        elif t == "LWPOLYLINE":
            pts = [(p[0], p[1]) for p in e.get_points("xy")]
            out.append(Ent("poly", role, layer, handle, pts, closed=bool(e.closed)))
        elif t == "POLYLINE" and not e.is_3d_polyline and not e.is_poly_face_mesh and not e.is_polygon_mesh:
            pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
            out.append(Ent("poly", role, layer, handle, pts, closed=bool(e.is_closed)))
        elif t == "ARC":
            c, r = e.dxf.center, e.dxf.radius
            a0, a1 = math.radians(e.dxf.start_angle), math.radians(e.dxf.end_angle)
            ends = [
                (c.x + r * math.cos(a0), c.y + r * math.sin(a0)),
                (c.x + r * math.cos(a1), c.y + r * math.sin(a1)),
            ]
            out.append(Ent("arc", role, layer, handle, ends, center=(c.x, c.y), radius=r))
        elif t in ("TEXT", "MTEXT", "ATTRIB"):
            if t == "MTEXT":
                text = e.plain_text().split("\n")[0]
                p = e.dxf.insert
                h = float(e.dxf.get("char_height", 0) or 0)
                width = 0.6 * h * len(text)
                ap = int(e.dxf.get("attachment_point", 1) or 1)
                col, row = (ap - 1) % 3, (ap - 1) // 3  # left, centre, right; top, middle, bottom
                x0 = -width * col / 2
                y0 = -h if row == 0 else (-h / 2 if row == 1 else 0.0)
                span = (x0, x0 + width, y0, y0 + h)
            else:
                text = e.dxf.text
                h = float(e.dxf.get("height", 0) or 0)
                width = 0.6 * h * len(str(text))
                halign = int(e.dxf.get("halign", 0) or 0)
                aligned = e.dxf.hasattr("align_point") and (halign or e.dxf.get("valign", 0))
                p = e.dxf.align_point if aligned else e.dxf.insert
                x0 = {1: -width / 2, 2: -width, 4: -width / 2}.get(halign, 0.0)
                span = (x0, x0 + width, 0.0, h)
            out.append(Ent("text", role, layer, handle, [(p.x, p.y)], text=str(text).strip(), span=span))

    for e in doc.modelspace():
        if e.dxftype() == "INSERT":
            ins_layer = e.dxf.layer
            try:
                parts = list(e.virtual_entities())
            except Exception:  # noqa: BLE001 - a block ezdxf cannot explode is skipped, not fatal
                continue
            for v in parts:
                layer = v.dxf.layer if v.dxf.layer not in ("0", "") else ins_layer
                add(v, layer, e.dxf.handle)
        else:
            add(e, e.dxf.layer, e.dxf.handle)
    return out


def _scale(doc: Any, ents: list[Ent]) -> tuple[float, bool]:
    code = int(doc.header.get("$INSUNITS", 0) or 0)
    if code in UNITS:
        return UNITS[code], False
    xs = [x for e in ents if e.role == "wall" for x, _ in e.pts]
    width = (max(xs) - min(xs)) if xs else 0.0
    return (1000.0 if 0 < width < 300 else 1.0), True


# --- walls -------------------------------------------------------------------------------------------


def _axis(p: tuple[float, float], q: tuple[float, float], tol: float = 1.0) -> str | None:
    if abs(p[1] - q[1]) <= tol and abs(p[0] - q[0]) > tol:
        return "h"
    if abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) > tol:
        return "v"
    return None


def _rect_piece(e: Ent, tmin: float, tmax: float) -> Piece | None:
    pts = e.pts[:-1] if len(e.pts) == 5 and e.pts[0] == e.pts[-1] else e.pts
    if len(pts) != 4:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    corners = {(round(x, 1), round(y, 1)) for x, y in pts}
    if corners != {
        (round(x0, 1), round(y0, 1)),
        (round(x1, 1), round(y0, 1)),
        (round(x1, 1), round(y1, 1)),
        (round(x0, 1), round(y1, 1)),
    }:
        return None
    w, d = x1 - x0, y1 - y0
    if w >= d and tmin <= d <= tmax:
        return Piece("h", (y0 + y1) / 2, x0, x1, d, [e.handle])
    if d > w and tmin <= w <= tmax:
        return Piece("v", (x0 + x1) / 2, y0, y1, w, [e.handle])
    return None


def _turned(p: Piece) -> Piece:
    """The same rectangle read along the other axis."""
    return Piece(
        "v" if p.axis == "h" else "h", (p.lo + p.hi) / 2, p.c - p.t / 2, p.c + p.t / 2, p.hi - p.lo, p.handles
    )


def _turn_short_pieces(pieces: list[Piece], tmin: float, tmax: float) -> list[Piece]:
    """A rectangle whose two sides could both be a wall's thickness (a short stretch of wall between a
    door and a window) is read along its short side. When read the other way it lines up with a wall of
    that thickness, and the way it was read lines up with none, it is a stretch of that wall: turn it."""

    def in_line(q: Piece, others: list[Piece]) -> bool:
        return any(o.axis == q.axis and abs(o.c - q.c) <= 1 and abs(o.t - q.t) <= 1 for o in others)

    out: list[Piece] = []
    for i, p in enumerate(pieces):
        others = pieces[:i] + pieces[i + 1 :]
        alt = _turned(p)
        if tmin <= alt.t <= tmax and in_line(alt, others) and not in_line(p, others):
            out.append(alt)
        else:
            out.append(p)
    return out


def _box(p: Piece) -> tuple[float, float, float, float]:
    return (
        (p.lo, p.c - p.t / 2, p.hi, p.c + p.t / 2)
        if p.axis == "h"
        else (p.c - p.t / 2, p.lo, p.c + p.t / 2, p.hi)
    )


def _drop_inside(pieces: list[Piece]) -> list[Piece]:
    """Drop a piece that lies wholly inside another: where an inner wall meets an outer one, some drawings
    carry the inner wall's outline into the outer wall, which would read as a short wall of its own. Its
    entities stay traceable on the wall that holds it."""
    out: list[Piece] = []
    boxes = [_box(p) for p in pieces]
    for i, p in enumerate(pieces):
        a = boxes[i]
        holder = next(
            (
                q
                for j, q in enumerate(pieces)
                if j != i
                and boxes[j][0] - 1 <= a[0]
                and boxes[j][1] - 1 <= a[1]
                and a[2] <= boxes[j][2] + 1
                and a[3] <= boxes[j][3] + 1
                and (boxes[j] != a or j < i)
            ),
            None,
        )
        if holder is None:
            out.append(p)
        else:
            holder.handles += [h for h in p.handles if h not in holder.handles]
    return out


def _line_pieces(lines: list[Ent], tmin: float, tmax: float) -> list[Piece]:
    """Pair parallel wall lines into wall pieces: each line once, the longest shared stretch first."""
    segs = []
    for e in lines:
        p, q = e.pts[0], e.pts[1]
        ax = _axis(p, q)
        if ax is None:
            continue
        if ax == "h":
            segs.append((ax, p[1], min(p[0], q[0]), max(p[0], q[0]), e.handle))
        else:
            segs.append((ax, p[0], min(p[1], q[1]), max(p[1], q[1]), e.handle))
    cands = []
    for i, a in enumerate(segs):
        for j in range(i + 1, len(segs)):
            b = segs[j]
            if a[0] != b[0]:
                continue
            d = abs(a[1] - b[1])
            if not tmin <= d <= tmax:
                continue
            lo, hi = max(a[2], b[2]), min(a[3], b[3])
            # A wall piece is longer than the wall is thick: the end caps of a short run (which face each
            # other across its length) do not pair up as a wall.
            if hi - lo > d + 1:
                cands.append((hi - lo, -d, i, j, lo, hi))
    cands.sort(reverse=True)
    used: set[int] = set()
    out = []
    for _, negd, i, j, lo, hi in cands:
        if i in used or j in used:
            continue
        used |= {i, j}
        a, b = segs[i], segs[j]
        out.append(Piece(a[0], (a[1] + b[1]) / 2, lo, hi, -negd, [a[4], b[4]]))
    return out


# --- the grid ----------------------------------------------------------------------------------------


class Grid:
    def __init__(self, x0: float, y0: float, x1: float, y1: float, res: float) -> None:
        pad = 6
        self.res = res
        self.x0, self.y0 = x0 - pad * res, y0 - pad * res
        self.nx = int(math.ceil((x1 - x0) / res)) + 2 * pad
        self.ny = int(math.ceil((y1 - y0) / res)) + 2 * pad
        self.block = np.zeros((self.ny, self.nx), dtype=bool)
        self.labels: np.ndarray = np.zeros((self.ny, self.nx), dtype=np.int32)
        self.outside = 0

    def cell(self, x: float, y: float) -> tuple[int, int]:
        return int((y - self.y0) // self.res), int((x - self.x0) // self.res)

    def segment(self, p: tuple[float, float], q: tuple[float, float]) -> None:
        n = max(2, int(math.dist(p, q) / (self.res / 3)) + 1)
        for k in range(n + 1):
            x = p[0] + (q[0] - p[0]) * k / n
            y = p[1] + (q[1] - p[1]) * k / n
            j, i = self.cell(x, y)
            if 0 <= j < self.ny and 0 <= i < self.nx:
                self.block[j, i] = True

    def rect(self, x0: float, y0: float, x1: float, y1: float) -> None:
        j0, i0 = self.cell(x0, y0)
        j1, i1 = self.cell(x1, y1)
        self.block[max(j0, 0) : min(j1, self.ny - 1) + 1, max(i0, 0) : min(i1, self.nx - 1) + 1] = True

    def fill(self) -> None:
        self.labels, _ = ndimage.label(~self.block)
        corner = self.labels[0, 0]
        self.outside = int(corner)

    def region(self, x: float, y: float) -> int:
        j, i = self.cell(x, y)
        if not (0 <= j < self.ny and 0 <= i < self.nx):
            return self.outside
        return int(self.labels[j, i])


# --- reading ----------------------------------------------------------------------------------------


def _box_gap(box: tuple[float, float, float, float], p: tuple[float, float]) -> float:
    """Distance from a point to a box (0 inside)."""
    dx = max(box[0] - p[0], 0.0, p[0] - box[2])
    dy = max(box[1] - p[1], 0.0, p[1] - box[3])
    return math.hypot(dx, dy)


def _bbox(pts: Iterable[tuple[float, float]]) -> tuple[float, float, float, float]:
    ps = list(pts)
    xs, ys = [p[0] for p in ps], [p[1] for p in ps]
    return min(xs), min(ys), max(xs), max(ys)


def _clusters(
    boxes: list[tuple[float, float, float, float]], gap: float
) -> list[tuple[float, float, float, float]]:
    """Union of overlapping (expanded) boxes: one box per separate drawing on the sheet."""
    groups = [list(b) for b in boxes]
    merged = True
    while merged:
        merged = False
        out: list[list[float]] = []
        for b in groups:
            for o in out:
                if b[0] - gap <= o[2] and o[0] - gap <= b[2] and b[1] - gap <= o[3] and o[1] - gap <= b[3]:
                    o[0], o[1], o[2], o[3] = (
                        min(o[0], b[0]),
                        min(o[1], b[1]),
                        max(o[2], b[2]),
                        max(o[3], b[3]),
                    )
                    merged = True
                    break
            else:
                out.append(list(b))
        groups = out
    return sorted((tuple(g) for g in groups), key=lambda g: (g[0], g[1]))  # type: ignore[misc]


def outline(mask: Any, x0: float, y0: float, res: float) -> list[tuple[float, float]]:
    """The outer boundary of a set of grid cells as a polygon (mm), corners only, counter-clockwise
    (``plangeom.cells_outline`` on an even grid)."""
    ny, nx = mask.shape
    return cells_outline(
        lambda i, j: bool(mask[j, i]),
        [x0 + i * res for i in range(nx + 1)],
        [y0 + j * res for j in range(ny + 1)],
    )


def room_type(name: str, reading: PackJson) -> str:
    low = f" {name.lower()} "
    types = reading.data.get("room_types") or {}
    for rtype, words in types.items():
        if any(str(w).lower() in low for w in words):
            return str(rtype)
    return "other"


def read_dxf(
    data: bytes,
    file_id: str,
    version: str,
    reading: PackJson,
    layout: LayoutPack,
    name: str | None = None,
) -> ReadResult:
    try:
        doc = ezdxf.read(io.StringIO(_decode(data)))
    except Exception as exc:  # noqa: BLE001 - any parse failure is reported, not raised
        raise ReadError(f"the file is not a readable DXF ({type(exc).__name__})") from exc
    roles = _roles(reading)
    ents = _entities(doc, roles)
    if not any(e.role == "wall" for e in ents):
        layers = sorted({e.layer for e in ents})
        raise ReadError(
            "no wall layer found; layers in the drawing: "
            + ", ".join(layers[:20])
            + " (add the wall layer to reading.json)"
        )
    scale, inferred = _scale(doc, ents)
    turn = _plan_angle(ents)
    if turn:
        c, s_ = math.cos(-turn), math.sin(-turn)

        def rot(p: tuple[float, float]) -> tuple[float, float]:
            return (p[0] * c - p[1] * s_, p[0] * s_ + p[1] * c)

        for e in ents:
            e.pts = [rot(p) for p in e.pts]
            if e.center:
                e.center = rot(e.center)
    for e in ents:
        e.pts = [(x * scale, y * scale) for x, y in e.pts]
        if e.center:
            e.center = (e.center[0] * scale, e.center[1] * scale)
        e.radius *= scale
        e.span = (e.span[0] * scale, e.span[1] * scale, e.span[2] * scale, e.span[3] * scale)
    reader = _Reader(ents, file_id, version, reading, layout, inferred, scale, name)
    if turn:
        reader.flag(
            "PLAN_ROTATED",
            f"The walls are drawn at {math.degrees(turn):.1f} degrees; the plan is read turned square",
            "info",
        )
    return reader.run()


def _plan_angle(ents: list[Ent]) -> float:
    """The angle the walls are drawn at, from square (radians, -45 to 45 degrees; 0 when square). Each wall
    segment votes with its length for its direction modulo 90 degrees."""
    sx = sy = 0.0
    for e in ents:
        if e.role != "wall" or e.kind not in ("line", "poly"):
            continue
        pts = e.pts + [e.pts[0]] if e.kind == "poly" and e.closed else e.pts
        for a, b in zip(pts, pts[1:], strict=False):
            n = math.hypot(b[0] - a[0], b[1] - a[1])
            t = 4 * math.atan2(b[1] - a[1], b[0] - a[0])
            sx, sy = sx + n * math.cos(t), sy + n * math.sin(t)
    if not sx and not sy:
        return 0.0
    angle = math.atan2(sy, sx) / 4
    return angle if abs(math.degrees(angle)) > 0.2 else 0.0


class _Reader:
    def __init__(
        self,
        ents: list[Ent],
        file_id: str,
        version: str,
        reading: PackJson,
        layout: LayoutPack,
        units_inferred: bool,
        scale: float,
        name: str | None,
    ) -> None:
        self.ents = ents
        self.file_id = file_id
        self.version = version
        self.reading = reading
        self.layout = layout
        self.flags: list[Flag] = []
        self.name = name
        self.res = float(reading.data.get("grid_mm", 50))
        self.outlines: dict[int, list[tuple[float, float]]] = {}  # per level, when not a rectangle
        self.bands: Any = None
        tr = reading.data.get("wall_thickness_mm") or [60, 600]
        self.tmin, self.tmax = float(tr[0]), float(tr[1])
        self.merge_gap = float(reading.data.get("merge_gap_mm", 3000))
        self.level_gap = float(reading.data.get("level_gap_mm", 1000))
        self.links: list[tuple[str, str]] = []  # rooms joined with no door (open plan, stair marks)
        self.region_links: list[tuple[str, str]] = []  # this level's open-plan pairs (rooms())
        self.marks: list[dict[str, list[str]]] = []  # per level: rooms holding UP and DN stair marks
        if units_inferred:
            self.flag(
                "UNITS_INFERRED",
                f"The drawing does not state its units; read as "
                f"{'metres' if scale == 1000 else 'millimetres'}",
            )

    def flag(self, code: str, message: str, severity: str = "review", handle: str | None = None) -> None:
        target = self.loc([handle]) if handle else None
        self.flags.append(Flag(code=code, message=message, severity=severity, target=target))  # type: ignore[arg-type]

    def loc(self, handles: list[str], layer: str | None = None, confidence: float = 1.0) -> SourceLocator:
        return SourceLocator(
            file_id=self.file_id,
            version=self.version,
            layer=layer,
            handle=",".join(sorted(set(handles))) if handles else None,
            confidence=confidence,
        )

    def assumed(self, *names: str) -> SourceLocator:
        return self.layout.locator(*names).model_copy(update={"confidence": 0.5})

    # --- main ---

    def run(self) -> ReadResult:
        walls_e = [e for e in self.ents if e.role == "wall"]
        boxes = [_bbox(e.pts) for e in walls_e]
        levels = _clusters(boxes, self.level_gap)
        titles = [e for e in self.ents if e.role == "title" and e.kind == "text"]
        scale_titles = not titles
        if not titles:
            # No title layer: a text that states a scale ("GROUND FLOOR 1:100") titles the plan above it.
            titles = [
                e
                for e in self.ents
                if e.kind == "text"
                and SCALE_TEXT.search(e.text)
                and all(_box_gap(b, e.pts[0]) > 0 for b in levels)  # inside a plan it is a note
            ]
            for t in titles:
                t.role = "title"
                t.text = SCALE_TEXT.sub("", t.text).strip(" -,") or t.text
        out_levels: list[Level] = []
        all_walls: list[Wall] = []
        all_ops: list[Opening] = []
        all_rooms: list[Room] = []
        slabs: list[Slab] = []
        footprints = []
        H = self.layout["storey_height"]
        slab_t = self.layout["slab_thickness"]
        plan_name = self.name
        stats: dict[str, Any] = {"levels": len(levels), "entities": len(self.ents)}
        used_titles: set[int] = set()
        for index, box in enumerate(levels):
            g = self.level_gap / 2
            inside = [
                e
                for e in self.ents
                if any(box[0] - g <= x <= box[2] + g and box[1] - g <= y <= box[3] + g for x, y in e.pts[:1])
            ]
            # The title is the nearest unused title text to the plan (plans side by side or stacked).
            near = [
                t for t in titles if id(t) not in used_titles and _box_gap(box, t.pts[0]) <= self.merge_gap
            ]
            title = min(near, key=lambda t: _box_gap(box, t.pts[0]), default=None)
            if title is not None:
                used_titles.add(id(title))
            level_name = "Ground floor" if index == 0 else f"Level {index}"
            if title and " - " in title.text:
                head, _, tail = title.text.rpartition(" - ")
                level_name = tail.strip() or level_name
                plan_name = plan_name or head.strip()
            elif title and scale_titles:
                level_name = " ".join(title.text.split()).capitalize()  # "GROUND FLOOR" names the level
            elif title:
                plan_name = plan_name or title.text
            level_src = [
                self.loc([title.handle], title.layer) if title else self.loc([]),
                self.assumed("storey_height"),
            ]
            out_levels.append(
                Level(index=index, name=level_name, elevation=index * H, height=H, sources=level_src)
            )
            walls, ops, rooms, fp = self.level(index, inside, box[0], box[1], H - slab_t)
            all_walls += walls
            all_ops += ops
            all_rooms += rooms
            footprints.append(fp)
            slabs.append(
                Slab(
                    id=f"L{index}.S",
                    level=index,
                    polygon=self.outlines.get(index)
                    or [(0.0, 0.0), (fp[0], 0.0), (fp[0], fp[1]), (0.0, fp[1])],
                    thickness=slab_t,
                    top=index * H,
                    sources=[self.assumed("slab_thickness", "storey_height")],
                )
            )
        fp0 = footprints[0]
        if any(abs(f[0] - fp0[0]) > 10 or abs(f[1] - fp0[1]) > 10 for f in footprints[1:]):
            self.flag(
                "FOOTPRINT_DIFFERS", "The levels have different outlines; the ground floor's is used", "info"
            )
        n = len(levels)
        slabs.append(
            Slab(
                id="ROOF",
                level=n,
                polygon=self.outlines.get(0) or [(0.0, 0.0), (fp0[0], 0.0), (fp0[0], fp0[1]), (0.0, fp0[1])],
                thickness=slab_t,
                top=n * H,
                sources=[self.assumed("slab_thickness", "storey_height")],
            )
        )
        self.flag(
            "HEIGHTS_ASSUMED",
            f"A plan does not give heights: storey {H:g} mm, slab {slab_t:g} mm, door and window heights and "
            "sills are taken from the pack (OD-80)",
        )
        # A stair drawn only as UP and DN marks joins the room with UP to the room with DN one level up.
        has_stair = {r.level for r in all_rooms if r.type == "stair"}
        for lower in range(n - 1):
            if lower in has_stair and lower + 1 in has_stair:
                continue
            ups = self.marks[lower]["UP"] if lower < len(self.marks) else []
            dns = self.marks[lower + 1]["DN"] if lower + 1 < len(self.marks) else []
            if len(ups) > 1 or len(dns) > 1:
                self.flag(
                    "STAIR_MARKS_SEVERAL",
                    f"Several UP or DN marks between {out_levels[lower].name} and "
                    f"{out_levels[lower + 1].name}: "
                    "each UP room is linked to each DN room; check the stairs",
                )
            if ups and dns:
                self.links += [(u, d) for u in ups for d in dns]
                self.flag(
                    "STAIR_FROM_MARKS",
                    f"The stair between {out_levels[lower].name} and {out_levels[lower + 1].name} "
                    "is read from "
                    "its UP and DN marks; no stair outline was read",
                    "info",
                )
        plan = FloorPlan(
            name=plan_name or "Floor plan",
            footprint=(round(fp0[0], 1), round(fp0[1], 1)),
            outline=self.outlines.get(0) or [],
            levels=out_levels,
            walls=all_walls,
            openings=all_ops,
            rooms=all_rooms,
            slabs=slabs,
            open_links=self.links,
        )
        stats |= {"walls": len(all_walls), "openings": len(all_ops), "rooms": len(all_rooms)}
        return ReadResult(plan, self.flags, stats)

    def level(
        self, index: int, ents: list[Ent], bx: float, by: float, wall_h: float
    ) -> tuple[list[Wall], list[Opening], list[Room], tuple[float, float]]:
        # Pieces, in drawing coordinates.
        wall_ents = [e for e in ents if e.role == "wall"]
        pieces: list[Piece] = []
        lines: list[Ent] = []
        skipped = 0
        for e in wall_ents:
            if e.kind == "poly" and e.closed:
                p = _rect_piece(e, self.tmin, self.tmax)
                if p:
                    pieces.append(p)
                    continue
                # Not a wall-sized rectangle: an outline of faces (an outer and an inner ring, or a wall run
                # traced around), so its edges pair with parallel edges a wall's thickness away.
                pts = e.pts + [e.pts[0]] if e.pts and e.pts[0] != e.pts[-1] else e.pts
                edges = [(a, b) for a, b in zip(pts, pts[1:], strict=False) if _axis(a, b)]
                if len(edges) < len(pts) - 1:
                    skipped += 1
                lines += [Ent("line", "wall", e.layer, e.handle, [a, b]) for a, b in edges]
            elif e.kind == "line":
                lines.append(e)
            elif e.kind == "poly":
                for a, b in zip(e.pts, e.pts[1:], strict=False):
                    lines.append(Ent("line", "wall", e.layer, e.handle, [a, b]))
        pieces += _line_pieces(lines, self.tmin, self.tmax)
        pieces = _drop_inside(_turn_short_pieces(pieces, self.tmin, self.tmax))
        if skipped:
            self.flag(
                "WALL_NOT_READ",
                f"Level {index}: {skipped} wall outline(s) are not axis-aligned rectangles",
                "info",
            )
        if not pieces:
            raise ReadError(f"level {index}: no wall pieces found on the wall layer")
        # The footprint: the outer faces of the walls.
        x0 = min(p.lo if p.axis == "h" else p.c - p.t / 2 for p in pieces)
        x1 = max(p.hi if p.axis == "h" else p.c + p.t / 2 for p in pieces)
        y0 = min(p.c - p.t / 2 if p.axis == "h" else p.lo for p in pieces)
        y1 = max(p.c + p.t / 2 if p.axis == "h" else p.hi for p in pieces)

        def sh(pt: tuple[float, float]) -> tuple[float, float]:
            return (pt[0] - x0, pt[1] - y0)

        for p in pieces:
            if p.axis == "h":
                p.c, p.lo, p.hi = p.c - y0, p.lo - x0, p.hi - x0
            else:
                p.c, p.lo, p.hi = p.c - x0, p.lo - y0, p.hi - y0
        W, D = x1 - x0, y1 - y0
        g = Grid(0.0, 0.0, W, D, self.res)
        for p in pieces:
            if p.axis == "h":
                g.rect(p.lo, p.c - p.t / 2, p.hi, p.c + p.t / 2)
            else:
                g.rect(p.c - p.t / 2, p.lo, p.c + p.t / 2, p.hi)
        for e in lines:
            g.segment(sh(e.pts[0]), sh(e.pts[1]))
        # Openings.
        gaps: list[Gap] = []
        for e in ents:
            if e.role == "window" and e.kind in ("line", "poly"):
                pts = [sh(p) for p in e.pts]
                for a, b in zip(pts, pts[1:], strict=False):
                    g.segment(a, b)
                    gap = self.window_gap(a, b, pieces, e.handle)
                    if gap:
                        gaps.append(gap)
            elif e.role == "door" and e.kind == "arc" and e.center:
                gap = self.door_gap(e, sh, pieces, g)
                if gap:
                    gaps.append(gap)
            elif e.role == "door" and e.kind == "line":
                pass  # leaves and jambs: the arc gives the opening
        gaps = self.merge_windows(gaps)
        g.fill()
        # The outline (stage D10): the cells inside the outside walls, their corners put on the walls' faces;
        # kept only when it is not the footprint's rectangle (an L-shaped plan).
        faces_x, faces_y = {0.0, W}, {0.0, D}
        for p in pieces:
            along, across = {p.lo, p.hi}, {p.c - p.t / 2, p.c + p.t / 2}
            faces_x |= along if p.axis == "h" else across
            faces_y |= across if p.axis == "h" else along

        def snap(v: float, faces: set[float]) -> float:
            best = min(faces, key=lambda f: abs(f - v))
            return round(best, 1) if abs(best - v) <= 2 * g.res else v

        shut = Grid(0.0, 0.0, W, D, self.res)  # the walls with their openings shut
        shut.block = g.block.copy()
        t_max = max(p.t for p in pieces)
        for gap in gaps:
            if gap.axis == "h":
                shut.rect(gap.lo, gap.c - t_max / 2, gap.hi, gap.c + t_max / 2)
            else:
                shut.rect(gap.c - t_max / 2, gap.lo, gap.c + t_max / 2, gap.hi)
        shut.fill()
        cells = outline(shut.labels != shut.outside, g.x0, g.y0, g.res)
        shape = simplify([(snap(x, faces_x), snap(y, faces_y)) for x, y in cells])
        self.outlines[index] = shape if len(shape) > 4 else []
        walls = self.join(pieces, gaps)
        bands = Grid(0.0, 0.0, W, D, self.res)  # each wall's band, across its openings: no room's floor
        for p, _ in walls:
            if p.axis == "h":
                bands.rect(p.lo, p.c - p.t / 2, p.hi, p.c + p.t / 2)
            else:
                bands.rect(p.c - p.t / 2, p.lo, p.c + p.t / 2, p.hi)
        self.bands = bands.block
        rooms, room_at = self.rooms(index, ents, sh, g, pieces)
        out_walls: list[Wall] = []
        out_ops: list[Opening] = []
        n_ops = 0
        for k, (p, wall_gaps) in enumerate(walls, start=1):
            wid = f"L{index}.W{k}"
            mid = (p.lo + p.hi) / 2
            sides = self.sides(g, p, mid, room_at)
            exterior = "outside" in sides
            spaces = [s for s in sides if s != "outside"]
            lo, hi = (p.lo + p.t / 2, p.hi - p.t / 2) if exterior else (p.lo, p.hi)
            if hi - lo < 1:
                lo, hi = p.lo, p.hi
            start, end = ((lo, p.c), (hi, p.c)) if p.axis == "h" else ((p.c, lo), (p.c, hi))
            out_walls.append(
                Wall(
                    id=wid,
                    level=index,
                    start=(round(start[0], 1), round(start[1], 1)),
                    end=(round(end[0], 1), round(end[1], 1)),
                    thickness=round(p.t, 1),
                    height=wall_h,
                    exterior=exterior,
                    spaces=spaces,
                    sources=[self.loc(p.handles, "wall"), self.assumed("storey_height", "slab_thickness")],
                )
            )
            for gp in self.split_by_room(g, p, wall_gaps, room_at):
                n_ops += 1
                centre = (gp.lo + gp.hi) / 2
                gsides = self.sides(g, p, centre, room_at)
                rooms_at = [s for s in gsides if s != "outside"]
                kind = gp.kind
                if kind == "door" and "outside" in gsides:
                    kind = "entrance"
                if kind == "window":
                    height, sill = self.layout["window_height"], self.layout["window_sill"]
                    names: tuple[str, ...] = ("window_height", "window_sill")
                else:
                    height, sill, names = self.layout["door_height"], 0.0, ("door_height",)
                prefix = {"door": "D", "entrance": "E", "window": "G"}[kind]
                out_ops.append(
                    Opening(
                        id=f"L{index}.{prefix}{n_ops}",
                        level=index,
                        wall=wid,
                        kind=kind,  # type: ignore[arg-type]
                        offset=round(centre - lo, 1),
                        width=round(gp.hi - gp.lo, 1),
                        height=height,
                        sill=sill,
                        connects=rooms_at,
                        sources=[self.loc(gp.handles, gp.kind), self.assumed(*names)],
                    )
                )
        # Stair marks: the rooms holding UP and DN, linked across levels by run().
        marks: dict[str, list[str]] = {"UP": [], "DN": []}
        for e in ents:
            word = e.text.strip().upper() if e.kind == "text" else ""
            key = "UP" if word == "UP" else "DN" if word in ("DN", "DOWN") else None
            if key:
                x, y = sh(e.pts[0])
                found = room_at(x, y)
                if found is None:  # inserted on a wall line: try the middle of the text
                    found = room_at(x + (e.span[0] + e.span[1]) / 2, y + (e.span[2] + e.span[3]) / 2)
                if found not in (None, "outside"):
                    if str(found) not in marks[key]:
                        marks[key].append(str(found))
                else:
                    self.flag(
                        "STAIR_MARK_NOT_READ",
                        f"Level {index}: a {key} mark is not in a named room",
                        "review",
                        e.handle,
                    )
        self.links += self.region_links
        self.marks.append(marks)
        return out_walls, out_ops, rooms, (round(W, 1), round(D, 1))

    def split_by_room(self, g: Grid, p: Piece, gaps: list[Gap], room_at: Any) -> list[Gap]:
        """A window running past a partition (a ribbon window across two rooms) becomes one window per room,
        found by sampling the inside of the window along its length; doors stay whole."""
        out: list[Gap] = []
        for gp in gaps:
            if gp.kind != "window" or gp.hi - gp.lo < 4 * g.res:
                out.append(gp)
                continue
            steps = max(2, int((gp.hi - gp.lo) / g.res))
            runs: list[tuple[str, float, float]] = []
            for k in range(steps):
                u = gp.lo + (k + 0.5) * (gp.hi - gp.lo) / steps
                inside = [s for s in self.sides(g, p, u, room_at) if s != "outside"]
                room = inside[0] if inside else ""
                a, b = gp.lo + k * (gp.hi - gp.lo) / steps, gp.lo + (k + 1) * (gp.hi - gp.lo) / steps
                if runs and runs[-1][0] == room:
                    runs[-1] = (room, runs[-1][1], b)
                else:
                    runs.append((room, a, b))
            rooms_on = [r for r in runs if r[0] and r[2] - r[1] >= 2 * g.res]
            if len(rooms_on) <= 1:
                out.append(gp)
                continue
            out += [Gap("window", gp.axis, gp.c, a, b, gp.handles) for _r, a, b in rooms_on]
        return out

    # --- openings ---

    def window_gap(
        self, a: tuple[float, float], b: tuple[float, float], pieces: list[Piece], handle: str
    ) -> Gap | None:
        ax = _axis(a, b)
        if ax is None:
            return None
        c = a[1] if ax == "h" else a[0]
        lo, hi = (min(a[0], b[0]), max(a[0], b[0])) if ax == "h" else (min(a[1], b[1]), max(a[1], b[1]))
        best = None
        for p in pieces:
            if p.axis == ax and abs(p.c - c) <= p.t / 2 + 1:
                best = p if best is None or abs(p.c - c) < abs(best.c - c) else best
        if best is None:
            return None
        return Gap("window", ax, best.c, lo, hi, [handle])

    def merge_windows(self, gaps: list[Gap]) -> list[Gap]:
        doors = [gp for gp in gaps if gp.kind == "door"]
        wins: dict[tuple[str, float], list[Gap]] = defaultdict(list)
        for gp in gaps:
            if gp.kind == "window":
                wins[(gp.axis, round(gp.c, 0))].append(gp)
        out = list(doors)
        for (_ax, _c), group in wins.items():
            group.sort(key=lambda gp: gp.lo)
            cur = group[0]
            for gp in group[1:]:
                if gp.lo <= cur.hi + 1:
                    cur = Gap("window", cur.axis, cur.c, cur.lo, max(cur.hi, gp.hi), cur.handles + gp.handles)
                else:
                    out.append(cur)
                    cur = gp
            out.append(cur)
        return out

    def door_gap(self, e: Ent, sh: Any, pieces: list[Piece], g: Grid) -> Gap | None:
        hinge = sh(e.center)
        ends = [sh(p) for p in e.pts]
        r = e.radius
        best, best_d = None, math.inf
        for p in pieces:
            along, perp = (hinge[0], hinge[1]) if p.axis == "h" else (hinge[1], hinge[0])
            d_perp = abs(perp - p.c)
            if d_perp > p.t / 2 + 2 * self.res:
                continue
            d_along = max(p.lo - along, 0.0, along - p.hi)
            d = max(d_perp - p.t / 2, 0.0) + d_along  # a hinge sits on the wall's face, not its centreline
            if d < best_d:
                best, best_d = p, d
        if best is None or best_d > 2 * self.res + 1:
            self.flag("DOOR_NOT_ON_WALL", "A door swing is not at a wall jamb", "info", e.handle)
            return None

        # The closed end of the swing lies along the wall from the hinge.
        def along_wall(pt: tuple[float, float]) -> float:
            dx, dy = pt[0] - hinge[0], pt[1] - hinge[1]
            return abs(dx) if best.axis == "h" else abs(dy)

        closed = max(ends, key=along_wall)
        g.segment(hinge, closed)
        h_al = hinge[0] if best.axis == "h" else hinge[1]
        c_al = closed[0] if best.axis == "h" else closed[1]
        lo, hi = min(h_al, c_al), max(h_al, c_al)
        if abs((hi - lo) - r) > 0.25 * r:
            lo, hi = (h_al, h_al + r) if c_al >= h_al else (h_al - r, h_al)
        return Gap("door", best.axis, best.c, lo, hi, [e.handle], hinge)

    # --- walls ---

    def join(self, pieces: list[Piece], gaps: list[Gap]) -> list[tuple[Piece, list[Gap]]]:
        """Join pieces in one line and of one thickness across a gap that holds an opening."""
        lines: dict[tuple[str, float, float], list[Piece]] = defaultdict(list)
        for p in pieces:
            lines[(p.axis, round(p.c, 0), round(p.t, 0))].append(p)
        used: set[int] = set()
        out: list[tuple[Piece, list[Gap]]] = []
        for (ax, c, _t), group in sorted(lines.items()):
            group.sort(key=lambda p: p.lo)
            mine = [gp for gp in gaps if gp.axis == ax and abs(gp.c - c) <= 1]
            cur = Piece(
                group[0].axis, group[0].c, group[0].lo, group[0].hi, group[0].t, list(group[0].handles)
            )
            held: list[Gap] = []
            for p in group[1:]:
                between = [gp for gp in mine if cur.hi - 1 <= (gp.lo + gp.hi) / 2 <= p.lo + 1]
                # Openings that fill the whole gap show the wall goes on, however wide the gap (a wide
                # window); merge_gap only limits gaps the openings do not fill.
                filled = bool(between) and (
                    min(gp.lo for gp in between) <= cur.hi + 1 and max(gp.hi for gp in between) >= p.lo - 1
                )
                if 1 < p.lo - cur.hi and between and (p.lo - cur.hi <= self.merge_gap or filled):
                    cur.hi = max(cur.hi, p.hi)
                    cur.handles += p.handles
                    held += between
                else:
                    out.append((cur, held))
                    cur = Piece(p.axis, p.c, p.lo, p.hi, p.t, list(p.handles))
                    held = []
            out.append((cur, held))
            used.update(id(gp) for gp in mine)
        # An opening at a wall's end (a door next to a corner) joins the wall it touches.
        for gp in gaps:
            if any(gp in held for _, held in out):
                continue
            centre = (gp.lo + gp.hi) / 2
            near = [
                (abs(centre - min(max(centre, p.lo), p.hi)), k)
                for k, (p, _) in enumerate(out)
                if p.axis == gp.axis and abs(p.c - gp.c) <= 1
            ]
            if near:
                _, k = min(near)
                p, held = out[k]
                p.lo, p.hi = min(p.lo, gp.lo), max(p.hi, gp.hi)
                held.append(gp)
            else:
                self.flag("OPENING_NOT_ON_WALL", f"A {gp.kind} is not on a wall line", "info", gp.handles[0])
        return out

    # --- rooms ---

    def rooms(
        self, index: int, ents: list[Ent], sh: Any, g: Grid, pieces: list[Piece]
    ) -> tuple[list[Room], Any]:
        def faces(axis: str, lo: float, hi: float) -> list[float]:
            """Faces of the walls of one direction that run alongside the stretch lo..hi (the room's side)."""
            out = set()
            for p in pieces:
                if p.axis == axis and min(p.hi, hi) - max(p.lo, lo) > 2 * self.res:
                    out |= {round(p.c - p.t / 2, 1), round(p.c + p.t / 2, 1)}
            return sorted(out)

        def snap(v: float, candidates: list[float]) -> float:
            best = min(candidates, key=lambda f: abs(f - v)) if candidates else v
            return best if abs(best - v) <= 2 * self.res else v

        labels = [
            e
            for e in ents
            if e.role == "room" and e.kind == "text" and e.text and not AREA_TEXT.match(e.text)
        ]
        if not labels:
            # No room-name layer: room names written on a general text layer (A-TEXT, TEXT, ...), less stair
            # marks such as UP and DN and anything that is only a number.
            fallback = {str(n).upper() for n in self.reading.data.get("label_fallback_layers") or []}
            marks = {str(n).upper() for n in self.reading.data.get("not_room_names") or []}
            labels = [
                e
                for e in ents
                if e.kind == "text"
                and e.role not in ("title", "room")
                and e.layer.upper() in fallback
                and e.text
                and not AREA_TEXT.match(e.text)
                and e.text.strip().upper() not in marks
            ]
            # A note or a level on a general layer is not a room name: only names of a known room type.
            labels = [e for e in self.joined_lines(labels) if room_type(e.text, self.reading) != "other"]
        else:
            labels = self.joined_lines(labels)
        # Labels by enclosed region. A region with one name is that room; a region holding several names is
        # an open-plan space (a kitchen open to the living room, a study open to the landing): it is shared
        # between the names, each grid cell going to the nearest name, and flagged.
        by_region: dict[int, list[tuple[Ent, tuple[float, float]]]] = defaultdict(list)
        for e in labels:
            pt = sh(e.pts[0])
            reg = self.label_region(g, pt, e.span)
            if reg == g.outside or reg == 0:
                self.flag(
                    "LABEL_NOT_IN_ROOM",
                    f"Room name '{e.text}' is not inside a closed room",
                    "review",
                    e.handle,
                )
                continue
            cx = pt[0] + (e.span[0] + e.span[1]) / 2
            cy = pt[1] + (e.span[2] + e.span[3]) / 2
            if any(o.text.strip().upper() == e.text.strip().upper() for o, _ in by_region[reg]):
                self.flag(
                    "LABEL_REPEATED", f"Room name '{e.text}' is written twice in one space", "info", e.handle
                )
                continue
            by_region[reg].append((e, (cx, cy)))
        owner = np.full(g.labels.shape, -1, dtype=np.int32)
        rooms: list[Room] = []
        self.region_links = []
        for reg, named in by_region.items():
            first = len(rooms)
            region = g.labels == reg
            if len(named) > 1:
                jj, ii = np.nonzero(region)
                xs_c = g.x0 + (ii + 0.5) * g.res
                ys_c = g.y0 + (jj + 0.5) * g.res
                d = np.stack([(xs_c - c[0]) ** 2 + (ys_c - c[1]) ** 2 for _, c in named])
                nearest = d.argmin(axis=0)
                nearest = self.connected_shares(region, jj, ii, nearest, d)
                names = ", ".join(f"'{e.text}'" for e, _ in named)
                self.flag(
                    "ROOMS_OPEN",
                    f"{names} share one open space: it is split between them by nearness, so their outlines "
                    "and areas are approximate",
                    "review",
                    named[0][0].handle,
                )
            for k, (e, _c) in enumerate(named):
                if len(named) > 1:
                    mask = np.zeros_like(region)
                    sel = nearest == k
                    mask[jj[sel], ii[sel]] = True
                    if not mask.any():
                        self.flag(
                            "LABEL_NO_SPACE",
                            f"Room name '{e.text}' is left with no space",
                            "review",
                            e.handle,
                        )
                        continue
                else:
                    mask = region
                room = self.room_from(index, len(rooms) + 1, e, g, mask, faces, snap, shared=len(named) > 1)
                owner[mask] = len(rooms)
                rooms.append(room)
            shares = [r.id for r in rooms[first:]]
            # The shares of one open space are joined to each other with no door.
            self.region_links += [(a, b) for i, a in enumerate(shares) for b in shares[i + 1 :]]
        # Enclosed spaces with no name: left out of the plan, flagged when they are room-sized.
        sizes = ndimage.sum_labels(np.ones_like(g.labels), g.labels, index=np.arange(g.labels.max() + 1))
        for reg in range(1, int(g.labels.max()) + 1):
            if reg == g.outside or reg in by_region:
                continue
            area = sizes[reg] * g.res**2 / 1e6
            if area >= 1.0:
                cells = np.argwhere(g.labels == reg)
                h, w = (cells.max(axis=0) - cells.min(axis=0) + 1) * g.res
                if min(h, w) >= 600:
                    self.flag(
                        "UNNAMED_SPACE", f"Level {index}: an enclosed space of {area:.1f} m² has no room name"
                    )
        ids = [r.id for r in rooms]

        def room_at(x: float, y: float) -> str | None:
            """The room at a point: "outside", a room id, or None (a wall, or a space with no name)."""
            reg = g.region(x, y)
            if reg == g.outside:
                return "outside"
            j, i = g.cell(x, y)
            if 0 <= j < g.ny and 0 <= i < g.nx and owner[j, i] >= 0:
                return ids[int(owner[j, i])]
            return None

        return rooms, room_at

    @staticmethod
    def grown(g: Grid, mask: Any) -> Any:
        """The space on a half-cell grid, with the half cells of wall that touch it added."""
        two = np.ones((2, 2), dtype=bool)
        up = np.kron(mask, two).astype(bool)
        wall = np.kron(g.block, two).astype(bool)
        return up | (ndimage.binary_dilation(up, structure=np.ones((3, 3), dtype=bool)) & wall)

    @staticmethod
    def connected_shares(region: Any, jj: Any, ii: Any, nearest: Any, d: Any) -> Any:
        """Keep each share of an open space in one piece: a piece cut off from the rest of its share (walls
        between) goes to the next-nearest name whose share it touches, so a share has one outline."""
        for _ in range(4 * len(d)):
            moved = False
            for k in range(len(d)):
                mask = np.zeros_like(region)
                sel = nearest == k
                mask[jj[sel], ii[sel]] = True
                parts, count = ndimage.label(mask)
                if count <= 1:
                    continue
                sizes = ndimage.sum_labels(mask, parts, index=np.arange(1, count + 1))
                keep = int(np.argmax(sizes)) + 1
                for part in range(1, count + 1):
                    if part == keep:
                        continue
                    piece = parts[jj, ii] == part
                    ring = ndimage.binary_dilation(parts == part) & region & (parts != part)
                    owners = np.zeros_like(parts)
                    owners[jj, ii] = nearest + 1
                    touching = {int(o) - 1 for o in np.unique(owners[ring]) if o and int(o) - 1 != k}
                    if not touching:
                        continue
                    nearest[piece] = min(touching, key=lambda o: float(d[o, piece].sum()))
                    moved = True
            if not moved:
                break
        return nearest

    def room_from(
        self, index: int, n: int, e: Ent, g: Grid, mask: Any, faces: Any, snap: Any, shared: bool
    ) -> Room:
        """A room's outline and area from its grid cells: the body (rows and columns at least 80 % as full as
        the fullest, so door recesses do not widen it), snapped to the wall faces alongside."""
        # Counted on a half-cell grid, with the half cell of wall beside the space given back to it: a wall
        # drawn on the grid takes about half a cell from each side (-1.4 % and -3 % on a real drawing
        # without this). The outline of a share is traced on the same cells, so outline and area agree.
        grown = self.grown(g, mask)
        cols = mask.sum(axis=0)
        rows = mask.sum(axis=1)
        # A share of an open space is outlined by all its cells: trimming is for door recesses in walls.
        keep = 0.0 if shared else 0.8
        ci = np.flatnonzero(cols > keep * cols.max())
        rj = np.flatnonzero(rows > keep * rows.max())
        i0, i1, j0, j1 = int(np.min(ci)), int(np.max(ci)), int(np.min(rj)), int(np.max(rj))
        bx0, by0 = g.x0 + i0 * g.res, g.y0 + j0 * g.res
        bx1, by1 = g.x0 + (i1 + 1) * g.res, g.y0 + (j1 + 1) * g.res
        fill = float(mask[j0 : j1 + 1, i0 : i1 + 1].sum()) / ((i1 - i0 + 1) * (j1 - j0 + 1))
        xs, ys = faces("v", by0, by1), faces("h", bx0, bx1)
        rx0, rx1 = snap(bx0, xs), snap(bx1, xs)
        ry0, ry1 = snap(by0, ys), snap(by1, ys)
        if shared:
            area = float(grown.sum()) * (g.res / 2) ** 2 / 1e6
            confidence = 0.6
        elif fill >= 0.9:
            area = (rx1 - rx0) * (ry1 - ry0) / 1e6
            confidence = 0.95
        else:
            area = float(grown.sum()) * (g.res / 2) ** 2 / 1e6
            confidence = 0.7
            self.flag(
                "ROOM_NOT_RECTANGULAR",
                f"{e.text}: not a rectangle; its outline is the bounding box, its area counted on the grid",
                "review",
                e.handle,
            )
        polygon = [
            (round(rx0, 1), round(ry0, 1)),
            (round(rx1, 1), round(ry0, 1)),
            (round(rx1, 1), round(ry1, 1)),
            (round(rx0, 1), round(ry1, 1)),
        ]
        shape = None if shared else self.l_shape(g, mask, faces, snap)
        if shape is not None:  # an L-shaped room (stage D10): its cells less the walls, on the wall faces
            polygon, area, confidence = shape, polygon_area(shape) / 1e6, 0.9
            self.flags = [
                f for f in self.flags if not (f.code == "ROOM_NOT_RECTANGULAR" and e.handle in str(f.target))
            ]
        if shared:
            # A share of an open space is not a rectangle: its outline follows its own cells.
            polygon = outline(grown, g.x0, g.y0, g.res / 2) or polygon
        return Room(
            id=f"L{index}.R{n}",
            level=index,
            name=e.text,
            type=room_type(e.text, self.reading),  # type: ignore[arg-type]
            polygon=polygon,
            area_m2=round(area, 2),
            sources=[self.loc([e.handle], e.layer, confidence)],
        )

    def l_shape(self, g: Grid, mask: Any, faces: Any, snap: Any) -> list[tuple[float, float]] | None:
        """A room's outline when it is not a rectangle: its cells less the walls' bands (so the recess of a
        doorway is not floor), traced and put on the wall faces. None for a rectangle, or when the outline
        does not match the cells."""
        body = mask & ~self.bands if self.bands is not None else mask
        body = ndimage.binary_opening(body, structure=np.ones((3, 3), dtype=bool))
        if not body.any():
            return None
        cells = outline(body, g.x0, g.y0, g.res)
        if len(cells) <= 4:
            return None
        xs0, ys0 = [p[0] for p in cells], [p[1] for p in cells]
        xf, yf = faces("v", min(ys0), max(ys0)), faces("h", min(xs0), max(xs0))
        shape = simplify([(round(snap(x, xf), 1), round(snap(y, yf), 1)) for x, y in cells])
        if len(shape) <= 4:
            return None
        counted = float(mask.sum()) * g.res**2
        if abs(polygon_area(shape) - counted) > 0.1 * counted:
            return None
        return shape

    @staticmethod
    def joined_lines(labels: list[Ent]) -> list[Ent]:
        """A room name written on two lines ("LIVING" over "ROOM") is one name: a text just below another,
        overlapping it across, is joined to it."""
        out: list[Ent] = []
        for e in sorted(labels, key=lambda t: -t.pts[0][1]):
            h = max(e.span[3] - e.span[2], 1.0)
            ex0, ex1 = e.pts[0][0] + e.span[0], e.pts[0][0] + e.span[1]
            above = None
            for o in out:
                oh = max(o.span[3] - o.span[2], 1.0)
                ox0, ox1 = o.pts[0][0] + o.span[0], o.pts[0][0] + o.span[1]
                gap = (o.pts[0][1] + o.span[2]) - (e.pts[0][1] + e.span[3])
                same = o.text.strip().upper() == e.text.strip().upper()  # a repeated name, not a second line
                if (
                    not same
                    and 0 <= gap <= 0.8 * max(h, oh)
                    and min(ex1, ox1) - max(ex0, ox0) > 0
                    and o.layer == e.layer
                ):
                    above = o
            if above is None:
                out.append(Ent(e.kind, e.role, e.layer, e.handle, list(e.pts), text=e.text, span=e.span))
                continue
            above.text = f"{above.text} {e.text}"
            above.handle = ",".join(sorted({*above.handle.split(","), e.handle}))
            ax, ay = above.pts[0]
            ex, ey = e.pts[0]
            above.span = (
                min(above.span[0], ex + e.span[0] - ax),
                max(above.span[1], ex + e.span[1] - ax),
                min(above.span[2], ey + e.span[2] - ay),
                above.span[3],
            )
        return out

    @staticmethod
    def label_region(g: Grid, pt: tuple[float, float], span: tuple[float, float, float, float]) -> int:
        """The enclosed region most of a label's text lies in: a left-aligned name in a narrow room may
        start inside a wall, so points across the whole text are sampled, not only its insertion point."""
        x0, x1, y0, y1 = span
        votes: Counter[int] = Counter()
        for fx in (0.1, 0.3, 0.5, 0.7, 0.9):
            for fy in (0.25, 0.75):
                reg = g.region(pt[0] + x0 + (x1 - x0) * fx, pt[1] + y0 + (y1 - y0) * fy)
                if reg not in (0, g.outside):
                    votes[reg] += 1
        if not votes:
            return g.region(*pt)
        return votes.most_common(1)[0][0]

    def sides(self, g: Grid, p: Piece, along: float, room_at: Any) -> list[str]:
        out: list[str] = []
        for side in (-1, 1):
            off = p.t / 2 + 2 * g.res
            x, y = (along, p.c + side * off) if p.axis == "h" else (p.c + side * off, along)
            found = room_at(x, y)
            if found is not None:
                out.append(found)
        return out
