"""The plan as a 3D model for the console viewer: walls with their openings cut, and the slabs.

Boxes only, in millimetres with z up (floor top of level 0 at z = 0). Display only: the model is
not a solid for analysis (block 6 builds its own mesh in Release 1 floor-plan phase B), and it leaves
out the roof slab so the rooms can be seen from above.
"""

from edp_b1_parser.mesh import Mesh
from edp_contracts.artifacts.floor_plan import FloorPlan
from edp_floorplan.geometry import Axis, axis, extent, openings_by_wall

# Box faces as quads over the corner order below (0-3 bottom, 4-7 top).
_QUADS = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))


class _Builder:
    def __init__(self) -> None:
        self.positions: list[float] = []
        self.indices: list[int] = []

    def box(self, corners: list[tuple[float, float]], z0: float, z1: float) -> None:
        """A prism over a four-corner footprint (counter-clockwise or clockwise) from z0 to z1."""
        if z1 - z0 <= 0.5:
            return
        base = len(self.positions) // 3
        for z in (z0, z1):
            for x, y in corners:
                self.positions += [round(x, 1), round(y, 1), round(z, 1)]
        for a, b, c, d in _QUADS:
            self.indices += [base + a, base + b, base + c, base + a, base + c, base + d]

    def mesh(self) -> Mesh:
        xs, ys, zs = self.positions[0::3], self.positions[1::3], self.positions[2::3]
        bbox = (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))
        return Mesh(positions=self.positions, indices=self.indices, bbox=bbox)


def plan_mesh(plan: FloorPlan) -> Mesh:
    b = _Builder()
    elevation = {lv.index: lv.elevation for lv in plan.levels}
    by_wall = openings_by_wall(plan)
    for w in plan.walls:
        a = axis(w)
        t = w.thickness / 2
        z0 = elevation[w.level]
        top = z0 + w.height
        lo, hi = extent(w)

        def piece(u0: float, u1: float, za: float, zb: float, a: Axis = a, t: float = t) -> None:
            b.box([a.at(u0, -t), a.at(u1, -t), a.at(u1, t), a.at(u0, t)], za, zb)

        u = lo
        for o in by_wall.get(w.id, []):
            o0, o1 = o.offset - o.width / 2, o.offset + o.width / 2
            if o0 > u:
                piece(u, o0, z0, top)
            piece(o0, o1, z0, z0 + o.sill)  # below a window
            piece(o0, o1, z0 + o.sill + o.height, top)  # above the opening
            u = max(u, o1)
        if hi > u:
            piece(u, hi, z0, top)
    top = len(plan.levels)
    for s in plan.slabs:
        if s.level == top:
            continue  # the roof stays in the plan but is left off the view, so the rooms can be seen
        xs = [p[0] for p in s.polygon]
        ys = [p[1] for p in s.polygon]
        corners = [(min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys))]
        b.box(corners, s.top - s.thickness, s.top)
    return b.mesh()
