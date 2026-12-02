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


def _role(layer: str, roles: dict[str, list[str]]) -> str:
    up = layer.upper()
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
    for e in ents:
        e.pts = [(x * scale, y * scale) for x, y in e.pts]
        if e.center:
            e.center = (e.center[0] * scale, e.center[1] * scale)
        e.radius *= scale
        e.span = (e.span[0] * scale, e.span[1] * scale, e.span[2] * scale, e.span[3] * scale)
    return _Reader(ents, file_id, version, reading, layout, inferred, scale, name).run()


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
        tr = reading.data.get("wall_thickness_mm") or [60, 600]
        self.tmin, self.tmax = float(tr[0]), float(tr[1])
        self.merge_gap = float(reading.data.get("merge_gap_mm", 3000))
        self.level_gap = float(reading.data.get("level_gap_mm", 1000))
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
        for index, box in enumerate(levels):
            g = self.level_gap / 2
            inside = [
                e
                for e in self.ents
                if any(box[0] - g <= x <= box[2] + g and box[1] - g <= y <= box[3] + g for x, y in e.pts[:1])
            ]
            title = next((t for t in titles if box[0] - g <= t.pts[0][0] <= box[2] + g), None)
            level_name = "Ground floor" if index == 0 else f"Level {index}"
            if title and " - " in title.text:
                head, _, tail = title.text.rpartition(" - ")
                level_name = tail.strip() or level_name
                plan_name = plan_name or head.strip()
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
                    polygon=[(0.0, 0.0), (fp[0], 0.0), (fp[0], fp[1]), (0.0, fp[1])],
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
                polygon=[(0.0, 0.0), (fp0[0], 0.0), (fp0[0], fp0[1]), (0.0, fp0[1])],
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
        plan = FloorPlan(
            name=plan_name or "Floor plan",
            footprint=(round(fp0[0], 1), round(fp0[1], 1)),
            levels=out_levels,
            walls=all_walls,
            openings=all_ops,
            rooms=all_rooms,
            slabs=slabs,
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
                else:
                    skipped += 1
            elif e.kind == "line":
                lines.append(e)
            elif e.kind == "poly":
                for a, b in zip(e.pts, e.pts[1:], strict=False):
                    lines.append(Ent("line", "wall", e.layer, e.handle, [a, b]))
        pieces += _line_pieces(lines, self.tmin, self.tmax)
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
        walls = self.join(pieces, gaps)
        rooms, region_room = self.rooms(index, ents, sh, g, pieces)
        out_walls: list[Wall] = []
        out_ops: list[Opening] = []
        n_ops = 0
        for k, (p, wall_gaps) in enumerate(walls, start=1):
            wid = f"L{index}.W{k}"
            mid = (p.lo + p.hi) / 2
            sides = self.sides(g, p, mid, region_room)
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
            for gp in wall_gaps:
                n_ops += 1
                centre = (gp.lo + gp.hi) / 2
                gsides = self.sides(g, p, centre, region_room)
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
        return out_walls, out_ops, rooms, (round(W, 1), round(D, 1))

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
                if 1 < p.lo - cur.hi <= self.merge_gap and between:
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
    ) -> tuple[list[Room], dict[int, str]]:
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
        region_room: dict[int, str] = {}
        rooms: list[Room] = []
        for e in labels:
            reg = self.label_region(g, sh(e.pts[0]), e.span)
            if reg == g.outside or reg == 0:
                self.flag(
                    "LABEL_NOT_IN_ROOM",
                    f"Room name '{e.text}' is not inside a closed room",
                    "review",
                    e.handle,
                )
                continue
            if reg in region_room:
                other = next(r for r in rooms if r.id == region_room[reg])
                self.flag(
                    "ROOMS_JOINED",
                    f"'{e.text}' and '{other.name}' share one enclosed space; read as one room",
                    "review",
                    e.handle,
                )
                continue
            mask = g.labels == reg
            cells = np.argwhere(mask)
            # The room's body: rows and columns at least 80 % as full as the fullest, so the recesses of
            # door openings in its walls do not widen the outline.
            cols = mask.sum(axis=0)
            rows = mask.sum(axis=1)
            ci = np.flatnonzero(cols >= 0.8 * cols.max())
            rj = np.flatnonzero(rows >= 0.8 * rows.max())
            i0, i1, j0, j1 = int(np.min(ci)), int(np.max(ci)), int(np.min(rj)), int(np.max(rj))
            bx0, by0 = g.x0 + i0 * g.res, g.y0 + j0 * g.res
            bx1, by1 = g.x0 + (i1 + 1) * g.res, g.y0 + (j1 + 1) * g.res
            fill = float(mask[j0 : j1 + 1, i0 : i1 + 1].sum()) / ((i1 - i0 + 1) * (j1 - j0 + 1))
            xs, ys = faces("v", by0, by1), faces("h", bx0, bx1)
            rx0, rx1 = snap(bx0, xs), snap(bx1, xs)
            ry0, ry1 = snap(by0, ys), snap(by1, ys)
            if fill >= 0.9:
                area = (rx1 - rx0) * (ry1 - ry0) / 1e6
                confidence = 0.95
            else:
                area = len(cells) * g.res**2 / 1e6
                confidence = 0.7
                self.flag(
                    "ROOM_NOT_RECTANGULAR",
                    f"{e.text}: not a rectangle; its outline is the bounding box, "
                    "its area counted on the grid",
                    "review",
                    e.handle,
                )
            rid = f"L{index}.R{len(rooms) + 1}"
            region_room[reg] = rid
            rooms.append(
                Room(
                    id=rid,
                    level=index,
                    name=e.text,
                    type=room_type(e.text, self.reading),  # type: ignore[arg-type]
                    polygon=[
                        (round(rx0, 1), round(ry0, 1)),
                        (round(rx1, 1), round(ry0, 1)),
                        (round(rx1, 1), round(ry1, 1)),
                        (round(rx0, 1), round(ry1, 1)),
                    ],
                    area_m2=round(area, 2),
                    sources=[self.loc([e.handle], e.layer, confidence)],
                )
            )
        # Enclosed spaces with no name: left out of the plan, flagged when they are room-sized.
        sizes = ndimage.sum_labels(np.ones_like(g.labels), g.labels, index=np.arange(g.labels.max() + 1))
        for reg in range(1, int(g.labels.max()) + 1):
            if reg == g.outside or reg in region_room:
                continue
            area = sizes[reg] * g.res**2 / 1e6
            if area >= 1.0:
                cells = np.argwhere(g.labels == reg)
                h, w = (cells.max(axis=0) - cells.min(axis=0) + 1) * g.res
                if min(h, w) >= 600:
                    self.flag(
                        "UNNAMED_SPACE", f"Level {index}: an enclosed space of {area:.1f} m² has no room name"
                    )
        return rooms, region_room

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

    def sides(self, g: Grid, p: Piece, along: float, region_room: dict[int, str]) -> list[str]:
        out: list[str] = []
        for s in (-1, 1):
            off = p.t / 2 + 2 * g.res
            x, y = (along, p.c + s * off) if p.axis == "h" else (p.c + s * off, along)
            reg = g.region(x, y)
            if reg == g.outside:
                out.append("outside")
            elif reg in region_room:
                out.append(region_room[reg])
        return out
