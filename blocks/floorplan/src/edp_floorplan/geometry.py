"""Shared plan geometry: walls as solid stretches between openings, in plan and in 3D."""

import math
from dataclasses import dataclass

from edp_contracts.artifacts.floor_plan import FloorPlan, Opening, Point, Wall


@dataclass(frozen=True)
class Axis:
    """A wall's centreline frame: ``origin`` + u * ``along`` + v * ``normal`` (left of travel)."""

    origin: Point
    along: Point
    normal: Point
    length: float

    def at(self, u: float, v: float = 0.0) -> Point:
        return (
            self.origin[0] + u * self.along[0] + v * self.normal[0],
            self.origin[1] + u * self.along[1] + v * self.normal[1],
        )


def axis(wall: Wall) -> Axis:
    dx, dy = wall.end[0] - wall.start[0], wall.end[1] - wall.start[1]
    length = math.hypot(dx, dy)
    if length == 0:
        raise ValueError(f"wall {wall.id} has no length")
    ux, uy = dx / length, dy / length
    return Axis(wall.start, (ux, uy), (-uy, ux), length)


def extent(wall: Wall) -> tuple[float, float]:
    """The wall's span along its axis: outside walls run on by half their thickness to close the corners."""
    a = axis(wall)
    ext = wall.thickness / 2 if wall.exterior else 0.0
    return -ext, a.length + ext


def openings_by_wall(plan: FloorPlan) -> dict[str, list[Opening]]:
    out: dict[str, list[Opening]] = {}
    for o in plan.openings:
        out.setdefault(o.wall, []).append(o)
    for ops in out.values():
        ops.sort(key=lambda o: o.offset)
    return out


def solid_runs(wall: Wall, openings: list[Opening]) -> list[tuple[float, float]]:
    """Stretches of the wall, along its axis, with no opening (full height)."""
    lo, hi = extent(wall)
    runs = []
    u = lo
    for o in sorted(openings, key=lambda o: o.offset):
        a, b = o.offset - o.width / 2, o.offset + o.width / 2
        if a > u:
            runs.append((u, a))
        u = max(u, b)
    if hi > u:
        runs.append((u, hi))
    return runs


def centroid(poly: list[Point]) -> Point:
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return sum(xs) / len(xs), sum(ys) / len(ys)
