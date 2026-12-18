"""Plan geometry for rooms and footprints that are not rectangles (stage D10, OD-93).

Two parts:

- **Pascal Editor's own plan geometry**, ported line for line from its TypeScript (MIT, vendored at
  ``pascal/vendor/core/src/agent-operations``): ``polygon_area``, ``polygon_bounds``, ``distance_to_segment``,
  ``point_on_segment``, ``point_in_polygon`` and ``polygon_contains_polygon`` from ``plan-geometry.ts``;
  ``door_keepout`` and ``aabbs_overlap`` from ``door-clearance.ts``, the clear zone a door needs on each side
  of its wall. Pascal works in metres; these take millimetres, so its constants are scaled.
- **Orthogonal outlines** (every edge runs west-east or south-north, as the layout draws them): cut into
  rectangles, the largest rectangle inside, the area two outlines share, and the outline of a set of cells.

Points are ``(x, y)`` in millimetres, x east, y north.
"""

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

Point = tuple[float, float]
Rect = tuple[float, float, float, float]  # x0, y0, x1, y1

# --- Pascal: plan-geometry.ts -----------------------------------------------------------------------------


def polygon_area(points: Sequence[Point]) -> float:
    if len(points) < 3:
        return 0.0
    area = 0.0
    for i, current in enumerate(points):
        nxt = points[(i + 1) % len(points)]
        area += current[0] * nxt[1] - nxt[0] * current[1]
    return abs(area) / 2


@dataclass(frozen=True)
class Bounds:
    min_x: float
    max_x: float
    min_y: float
    max_y: float

    @property
    def width(self) -> float:
        return self.max_x - self.min_x

    @property
    def depth(self) -> float:
        return self.max_y - self.min_y


def polygon_bounds(points: Sequence[Point]) -> Bounds:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return Bounds(min(xs), max(xs), min(ys), max(ys))


def distance_to_segment(point: Point, a: Point, b: Point) -> float:
    """The shortest distance from a point to the segment a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    t = (
        0.0
        if length2 == 0
        else max(0.0, min(1.0, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / length2))
    )
    return float(((point[0] - (a[0] + t * dx)) ** 2 + (point[1] - (a[1] + t * dy)) ** 2) ** 0.5)


def point_on_segment(point: Point, a: Point, b: Point, tolerance: float = 1e-6) -> bool:
    # A segment of no length (an outline's repeated corner) is its one point, not every point.
    if a == b:
        return float(((point[0] - a[0]) ** 2 + (point[1] - a[1]) ** 2) ** 0.5) <= tolerance
    cross = (point[1] - a[1]) * (b[0] - a[0]) - (point[0] - a[0]) * (b[1] - a[1])
    if abs(cross) > tolerance:
        return False
    dot = (point[0] - a[0]) * (b[0] - a[0]) + (point[1] - a[1]) * (b[1] - a[1])
    if dot < -tolerance:
        return False
    len_sq = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2
    return dot <= len_sq + tolerance


def point_in_polygon(point: Point, polygon: Sequence[Point], include_boundary: bool = True) -> bool:
    if len(polygon) < 3:
        return False
    inside = False
    x, y = point
    j = len(polygon) - 1
    for i in range(len(polygon)):
        a, b = polygon[i], polygon[j]
        if point_on_segment(point, a, b):
            return include_boundary
        if (a[1] > y) != (b[1] > y) and x < ((b[0] - a[0]) * (y - a[1])) / (b[1] - a[1]) + a[0]:
            inside = not inside
        j = i
    return inside


def polygon_contains_polygon(outer: Sequence[Point], inner: Sequence[Point]) -> bool:
    return all(point_in_polygon(p, outer, True) for p in inner)


# --- Pascal: door-clearance.ts ----------------------------------------------------------------------------

DEFAULT_DOOR_CLEAR_DEPTH = 650.0  # plan depth cleared on each side of the wall face through the opening
DEFAULT_DOOR_SIDE_PAD = 50.0  # extra half-width beyond the door leaf along the wall
DOOR_WALKWAY_DEPTH = 350.0  # depth kept free on the side a door does not swing to: room to walk through


@dataclass(frozen=True)
class DoorKeepout:
    """The box a door keeps clear: the full clear depth on the side it swings to, a walkway on the other."""

    door: str
    wall: str
    box: Rect
    centre: Point
    normal: Point  # the wall's normal; ``inward`` is its + side
    swing: str  # "inward" or "outward" (of the normal), or "" when not known


def aabbs_overlap(a: Rect, b: Rect, gap: float = 0.0) -> bool:
    """True when A and B come closer than ``gap`` (including penetration)."""
    return a[2] + gap > b[0] and a[0] - gap < b[2] and a[3] + gap > b[1] and a[1] - gap < b[3]


def door_keepout(
    door: str,
    wall: str,
    start: Point,
    end: Point,
    local_x: float,
    width: float,
    swing: str = "",
    clear_depth: float = DEFAULT_DOOR_CLEAR_DEPTH,
    side_pad: float = DEFAULT_DOOR_SIDE_PAD,
) -> DoorKeepout | None:
    """Pascal's ``doorKeepoutFromWall``: ``local_x`` is the door's centre along the wall from ``start``."""
    length = ((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5
    if length <= 1e-6:
        return None
    dx, dy = (end[0] - start[0]) / length, (end[1] - start[1]) / length
    nx, ny = -dy, dx
    half = width / 2 + side_pad
    # The leaf needs the full depth where it swings; the other side only needs a walkway. Without a known
    # swing, both sides get the full depth.
    walkway = min(clear_depth, DOOR_WALKWAY_DEPTH)
    if swing == "inward":
        back, front = -walkway, clear_depth
    elif swing == "outward":
        back, front = -clear_depth, walkway
    else:
        back, front = -clear_depth, clear_depth
    corners = []
    for along in (local_x - half, local_x + half):
        cx, cy = start[0] + dx * along, start[1] + dy * along
        for side in (back, front):
            corners.append((cx + nx * side, cy + ny * side))
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return DoorKeepout(
        door=door,
        wall=wall,
        box=(min(xs), min(ys), max(xs), max(ys)),
        centre=(start[0] + dx * local_x, start[1] + dy * local_x),
        normal=(nx, ny),
        swing=swing,
    )


# --- orthogonal outlines ----------------------------------------------------------------------------------


def ccw(poly: Sequence[Point]) -> list[Point]:
    """The outline counter-clockwise."""
    s = sum(
        poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
        for i in range(len(poly))
    )
    return list(poly) if s >= 0 else list(reversed(poly))


def _grid(polys: Sequence[Sequence[Point]]) -> tuple[list[float], list[float]]:
    xs = sorted({round(p[0], 3) for poly in polys for p in poly})
    ys = sorted({round(p[1], 3) for poly in polys for p in poly})
    return xs, ys


def _cells(poly: Sequence[Point], xs: list[float], ys: list[float]) -> list[list[bool]]:
    """Which cells of the grid ``xs`` by ``ys`` lie inside the outline (tested at their middles)."""
    return [
        [
            point_in_polygon(((xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2), poly, False)
            for i in range(len(xs) - 1)
        ]
        for j in range(len(ys) - 1)
    ]


def rectangles(poly: Sequence[Point]) -> list[Rect]:
    """An orthogonal outline cut into rectangles: strips south to north, a strip's runs joined with the run
    of the strip below when they match. A rectangle gives itself."""
    xs, ys = _grid([poly])
    cells = _cells(poly, xs, ys)
    out: list[list[float]] = []
    open_: dict[tuple[float, float], list[float]] = {}
    for j in range(len(ys) - 1):
        runs: list[tuple[float, float]] = []
        i = 0
        while i < len(xs) - 1:
            if cells[j][i]:
                k = i
                while k + 1 < len(xs) - 1 and cells[j][k + 1]:
                    k += 1
                runs.append((xs[i], xs[k + 1]))
                i = k + 1
            else:
                i += 1
        nxt: dict[tuple[float, float], list[float]] = {}
        for run in runs:
            if run in open_:
                open_[run][3] = ys[j + 1]
                nxt[run] = open_.pop(run)
            else:
                r = [run[0], ys[j], run[1], ys[j + 1]]
                out.append(r)
                nxt[run] = r
        open_ = nxt
    return [(r[0], r[1], r[2], r[3]) for r in out]


def largest_rectangle(poly: Sequence[Point], widest: bool = False) -> Rect:
    """The largest rectangle inside an orthogonal outline; with ``widest``, the one whose shorter side is
    longest (the larger of those). For a rectangle, the rectangle itself."""
    xs, ys = _grid([poly])
    cells = _cells(poly, xs, ys)
    best: Rect = (0.0, 0.0, 0.0, 0.0)
    best_key = (-1.0, -1.0)
    nx, ny = len(xs) - 1, len(ys) - 1
    for j0 in range(ny):
        for i0 in range(nx):
            if not cells[j0][i0]:
                continue
            i_end = nx  # the run east of (i0, j0) shrinks as rows are added north
            for j1 in range(j0, ny):
                k = i0
                while k < i_end and cells[j1][k]:
                    k += 1
                i_end = k
                if i_end == i0:
                    break
                w, h = xs[i_end] - xs[i0], ys[j1 + 1] - ys[j0]
                key = (min(w, h), w * h) if widest else (w * h, 0.0)
                if key > best_key:
                    best_key, best = key, (xs[i0], ys[j0], xs[i_end], ys[j1 + 1])
    return best


def clear_dims(poly: Sequence[Point]) -> tuple[float, float]:
    """A room's clear width and length (mm): the sides of the widest rectangle that fits inside its outline
    (an L-shaped room is as wide as its wider arm)."""
    x0, y0, x1, y1 = largest_rectangle(poly, widest=True)
    return min(x1 - x0, y1 - y0), max(x1 - x0, y1 - y0)


def overlap_area(a: Sequence[Point], b: Sequence[Point]) -> float:
    """The area two orthogonal outlines share (mm²)."""
    total = 0.0
    for ax0, ay0, ax1, ay1 in rectangles(a):
        for bx0, by0, bx1, by1 in rectangles(b):
            total += max(0.0, min(ax1, bx1) - max(ax0, bx0)) * max(0.0, min(ay1, by1) - max(ay0, by0))
    return total


def cells_outline(
    inside: Callable[[int, int], bool], xs: Sequence[float], ys: Sequence[float]
) -> list[Point]:
    """The outer boundary of the cells ``inside(i, j)`` of the grid ``xs`` by ``ys`` as a polygon, corners
    only, counter-clockwise. Every cell edge between a cell in the set and one outside it is a boundary edge,
    directed so the set lies on its left; the edges chain into closed walks and the longest is the outline.
    Cells touching only at a corner stay in one walk; a free-standing hole is not in the outline."""
    nx, ny = len(xs) - 1, len(ys) - 1
    nxt: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for j in range(ny):
        for i in range(nx):
            if not inside(i, j):
                continue
            if j == 0 or not inside(i, j - 1):
                nxt[(i, j)].append((i + 1, j))  # bottom edge, west to east
            if i == nx - 1 or not inside(i + 1, j):
                nxt[(i + 1, j)].append((i + 1, j + 1))  # east edge, south to north
            if j == ny - 1 or not inside(i, j + 1):
                nxt[(i + 1, j + 1)].append((i, j + 1))  # top edge, east to west
            if i == 0 or not inside(i - 1, j):
                nxt[(i, j + 1)].append((i, j))  # west edge, north to south
    # Every vertex has as many boundary edges in as out, so the edges touching one another form a closed walk
    # that uses each edge once (Hierholzer).
    loops: list[list[tuple[int, int]]] = []
    for v0 in list(nxt):
        if not nxt[v0]:
            continue
        stack, walk = [v0], []
        while stack:
            v = stack[-1]
            if nxt.get(v):
                stack.append(nxt[v].pop())
            else:
                walk.append(stack.pop())
        walk.reverse()
        loops.append(walk[:-1])
    best = max(loops, key=len) if loops else []
    corners = []
    for k, p in enumerate(best):
        a, c = best[k - 1], best[(k + 1) % len(best)]
        if (p[0] - a[0], p[1] - a[1]) != (c[0] - p[0], c[1] - p[1]):  # direction changes: a corner
            corners.append((round(xs[p[0]], 1), round(ys[p[1]], 1)))
    return corners


def rect_less(rect: Rect, cuts: Sequence[Rect]) -> list[Point]:
    """The outline of a rectangle with the given rectangles taken out of it (an L-shaped room or footprint);
    empty when nothing is left. The cuts must leave one piece."""
    x0, y0, x1, y1 = rect
    xs = sorted({x0, x1, *(min(max(v, x0), x1) for c in cuts for v in (c[0], c[2]))})
    ys = sorted({y0, y1, *(min(max(v, y0), y1) for c in cuts for v in (c[1], c[3]))})

    def inside(i: int, j: int) -> bool:
        mx, my = (xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2
        return not any(c[0] < mx < c[2] and c[1] < my < c[3] for c in cuts)

    return cells_outline(inside, xs, ys)


def plan_outline(footprint: tuple[float, float], outline: Sequence[Point]) -> list[Point]:
    """A plan's outside outline: its own, else its footprint's rectangle."""
    if len(outline) >= 3:
        return list(outline)
    w, d = footprint
    return [(0.0, 0.0), (w, 0.0), (w, d), (0.0, d)]


def corner_cuts(footprint: tuple[float, float], outline: Sequence[Point]) -> list[tuple[str, float, float]]:
    """The corners an outline leaves out of its footprint's rectangle, as (corner, width, depth) in mm; empty
    when the outline is the rectangle or is not a rectangle less corner rectangles."""
    w, d = footprint
    if len(outline) < 3:
        return []
    out = []
    for corner, (cx, cy) in (
        ("south-west", (0.0, 0.0)),
        ("south-east", (w, 0.0)),
        ("north-east", (w, d)),
        ("north-west", (0.0, d)),
    ):
        if any(abs(p[0] - cx) < 0.5 and abs(p[1] - cy) < 0.5 for p in outline):
            continue
        on_y = [
            p[0] for p in outline if abs(p[1] - cy) < 0.5
        ]  # the outline along the corner's south or north
        on_x = [p[1] for p in outline if abs(p[0] - cx) < 0.5]
        if not on_y or not on_x:
            return []
        cut_w = (w - max(on_y)) if cx > 0 else min(on_y)
        cut_d = (d - max(on_x)) if cy > 0 else min(on_x)
        out.append((corner, cut_w, cut_d))
    rebuilt = rect_less(
        (0.0, 0.0, w, d),
        [
            (
                (w - cw) if "east" in c else 0.0,
                (d - cd) if "north" in c else 0.0,
                w if "east" in c else cw,
                d if "north" in c else cd,
            )
            for c, cw, cd in out
        ],
    )
    if abs(polygon_area(rebuilt) - polygon_area(outline)) > 1.0:
        return []
    return out


def simplify(poly: Sequence[Point]) -> list[Point]:
    """An outline without repeated corners or corners on a straight run."""
    pts = [p for i, p in enumerate(poly) if p != poly[i - 1]] if poly else []
    changed = True
    while changed and len(pts) > 3:
        changed = False
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            if abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) < 1e-6:
                del pts[i]
                changed = True
                break
    return pts
