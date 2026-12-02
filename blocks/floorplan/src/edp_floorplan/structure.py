"""Slab check for a floor plan (floor-plan phase B; OD-79, OD-81): deflection of every slab panel.

Each floor slab above level 0, and the roof, is checked over each room of the level below it: one
rectangular panel per room, simply supported along its four edges on the walls around the room. Spans
are effective spans: the room's clear span plus min(h/2, t/2) at each support (EN 1992-1-1 5.3.2.2(1)).

Load: self weight (density times thickness), finishes and the imposed load for a floor or a roof, all
characteristic (factor 1.0). Limit: the shorter effective span divided by the pack's span ratio.

Solve: a structured mesh of 20-node bricks (C3D20R), two layers through the thickness, run in CalculiX
through block 6's connector (``edp_b6_solvers.calculix``; GPL, a separate process, plan §9). The panel
bottom edges are held vertically; a corner and the next one along x stop rigid movement in plan. The
pressure acts on the top face. Every panel also gets Navier's series solution for a thin, simply
supported plate, as a cross-check; when CalculiX is not installed, the check uses that solution alone
and says so.

Limits of the model (said in the report): linear elastic, uncracked concrete, no creep or shrinkage,
no reinforcement, every edge simply supported (no continuity over walls), no opening over a stair.
Long-term deflection of a real concrete slab is larger; this check is a first screen, not a design.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

from edp_contracts import SourceLocator
from edp_contracts.artifacts.floor_plan import FloorPlan, Room, SlabChecks, SlabPanel
from edp_floorplan.pack import PackError, PackJson


@dataclass(frozen=True)
class Settings:
    E: float
    nu: float
    density: float
    finishes: float
    imposed_floor: float
    imposed_roof: float
    span_ratio: float
    max_element: float
    min_per_side: int
    layers: int
    timeout: float
    skip: frozenset[str]


def settings(pack: PackJson) -> Settings:
    d = pack.data
    try:
        c, loads, mesh = d["concrete"], d["loads_kN_m2"], d["mesh"]
        return Settings(
            E=float(c["E_MPa"]),
            nu=float(c["nu"]),
            density=float(c["density_kN_m3"]),
            finishes=float(loads["finishes"]),
            imposed_floor=float(loads["imposed_floor"]),
            imposed_roof=float(loads["imposed_roof"]),
            span_ratio=float(d["deflection_span_ratio"]),
            max_element=float(mesh["max_element_mm"]),
            min_per_side=int(mesh["min_elements_per_side"]),
            layers=int(mesh["layers"]),
            timeout=float(d["timeout_s"]),
            skip=frozenset(d.get("skip_room_types") or []),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise PackError(f"structure.json is missing or has a bad value: {exc}") from exc


def navier(a: float, b: float, h: float, q: float, E: float, nu: float, terms: int = 41) -> float:
    """Centre deflection (mm) of a simply supported thin plate a x b (mm), thickness h, uniform q (MPa).

    Timoshenko and Woinowsky-Krieger, Theory of Plates and Shells, §30 (Navier's double series)."""
    D = E * h**3 / (12 * (1 - nu**2))
    total = 0.0
    for m in range(1, terms + 1, 2):
        for n in range(1, terms + 1, 2):
            sign = (-1) ** ((m - 1) // 2 + (n - 1) // 2)
            total += sign / (m * n * (m**2 / a**2 + n**2 / b**2) ** 2)
    return 16 * q / (math.pi**6 * D) * total


# --- the brick mesh --------------------------------------------------------------------------------

# C3D20 node order on the unit cube, as (i, j, k) half-steps: corners bottom then top, mid-edges bottom,
# mid-edges top, then the four vertical mid-edges (CalculiX / Abaqus numbering).
_C3D20 = [
    (0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0),
    (0, 0, 2), (2, 0, 2), (2, 2, 2), (0, 2, 2),
    (1, 0, 0), (2, 1, 0), (1, 2, 0), (0, 1, 0),
    (1, 0, 2), (2, 1, 2), (1, 2, 2), (0, 1, 2),
    (0, 0, 1), (2, 0, 1), (2, 2, 1), (0, 2, 1),
]  # fmt: skip


@dataclass
class PanelMesh:
    nodes: dict[int, tuple[float, float, float]]
    elements: list[list[int]]
    top: list[int]  # element ids in the top layer (pressure on face 2)
    supports: list[int]  # bottom edge nodes, held vertically
    corner_a: int  # (0, 0, 0): held in x and y
    corner_b: int  # (a, 0, 0): held in y


def panel_mesh(a: float, b: float, h: float, s: Settings) -> PanelMesh:
    nx = max(s.min_per_side, math.ceil(a / s.max_element))
    ny = max(s.min_per_side, math.ceil(b / s.max_element))
    nz = max(1, s.layers)
    ids: dict[tuple[int, int, int], int] = {}
    nodes: dict[int, tuple[float, float, float]] = {}

    def node(i: int, j: int, k: int) -> int:
        key = (i, j, k)
        if key not in ids:
            ids[key] = len(ids) + 1
            nodes[ids[key]] = (a * i / (2 * nx), b * j / (2 * ny), h * k / (2 * nz))
        return ids[key]

    elements: list[list[int]] = []
    top: list[int] = []
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                eid = len(elements) + 1
                conn = [node(2 * i + di, 2 * j + dj, 2 * k + dk) for di, dj, dk in _C3D20]
                elements.append([eid, *conn])
                if k == nz - 1:
                    top.append(eid)
    supports = [n for (i, j, k), n in ids.items() if k == 0 and (i in (0, 2 * nx) or j in (0, 2 * ny))]
    return PanelMesh(nodes, elements, top, sorted(supports), ids[(0, 0, 0)], ids[(2 * nx, 0, 0)])


def deck(m: PanelMesh, s: Settings, q: float) -> str:
    """CalculiX input: units mm, N, MPa; ``q`` the pressure on the top face (MPa)."""

    def rows(values: list[int]) -> list[str]:
        return [", ".join(str(v) for v in values[i : i + 12]) for i in range(0, len(values), 12)]

    out = ["*HEADING", "EDP floor-plan slab panel", "*NODE, NSET=NALL"]
    out += [f"{n}, {x:.6g}, {y:.6g}, {z:.6g}" for n, (x, y, z) in sorted(m.nodes.items())]
    out.append("*ELEMENT, TYPE=C3D20R, ELSET=EALL")
    for e in m.elements:
        out.append(", ".join(str(v) for v in e[:16]) + ",")
        out.append(", ".join(str(v) for v in e[16:]))
    out.append("*ELSET, ELSET=ETOP")
    out += rows(m.top)
    out.append("*NSET, NSET=NSUP")
    out += rows(m.supports)
    out += [
        "*MATERIAL, NAME=CONCRETE",
        "*ELASTIC",
        f"{s.E:.6g}, {s.nu:.6g}",
        "*SOLID SECTION, ELSET=EALL, MATERIAL=CONCRETE",
        "*STEP",
        "*STATIC",
        "*BOUNDARY",
        "NSUP, 3, 3, 0.0",
        f"{m.corner_a}, 1, 2, 0.0",
        f"{m.corner_b}, 2, 2, 0.0",
        "*DLOAD",
        f"ETOP, P2, {q:.9g}",
        "*NODE PRINT, NSET=NALL",
        "U",
        "*EL PRINT, ELSET=EALL",
        "S",
        "*END STEP",
    ]
    return "\n".join(out) + "\n"


# --- panels ------------------------------------------------------------------------------------------


# A panel solver: (a, b, h, q, settings) -> (largest deflection mm, element count, solver version), or
# None when the solver cannot run.
Solver = Callable[[float, float, float, float, "Settings"], tuple[float, int, str | None] | None]


def _bbox(room: Room) -> tuple[float, float, float, float]:
    xs = [p[0] for p in room.polygon]
    ys = [p[1] for p in room.polygon]
    return min(xs), min(ys), max(xs), max(ys)


def _support_t(plan: FloorPlan, room: Room) -> float:
    """The thinnest wall that carries the panel: the effective span allowance uses min(h/2, t/2)."""
    walls = [w.thickness for w in plan.walls if w.level == room.level and room.id in w.spaces]
    return min(walls) if walls else 0.0


def check_slabs(
    plan: FloorPlan,
    pack: PackJson,
    plan_uri: str,
    solve: Solver | None = None,
) -> SlabChecks:
    """Every slab panel's deflection; ``solve`` runs one panel (default: CalculiX when installed)."""
    s = settings(pack)
    solver = solve if solve is not None else calculix_solver()
    panels: list[SlabPanel] = []
    skipped: list[str] = []
    version = None
    top_level = len(plan.levels)
    slabs = {sl.level: sl for sl in plan.slabs}
    for sl_level in range(1, top_level + 1):
        slab = slabs.get(sl_level)
        if slab is None:
            continue
        roof = sl_level == top_level
        h = slab.thickness
        load = s.density * h / 1000 + s.finishes + (s.imposed_roof if roof else s.imposed_floor)
        q = load / 1000  # kN/m2 -> N/mm2
        for room in (r for r in plan.rooms if r.level == sl_level - 1):
            if room.type in s.skip:
                skipped.append(f"{room.name} (level {room.level}): {room.type} panels are not checked")
                continue
            x0, y0, x1, y1 = _bbox(room)
            allowance = 2 * min(h / 2, _support_t(plan, room) / 2)
            a, b = (x1 - x0) + allowance, (y1 - y0) + allowance
            w_navier = navier(a, b, h, q, s.E, s.nu)
            method = "navier"
            elements = None
            w = w_navier
            if solver is not None:
                result = solver(a, b, h, q, s)
                if result is not None:
                    w, elements, version = result
                    method = "calculix"
            limit = min(a, b) / s.span_ratio
            sources: list[SourceLocator] = [
                *room.sources,
                *slab.sources,
                pack.locator("concrete,loads_kN_m2,deflection_span_ratio"),
            ]
            panels.append(
                SlabPanel(
                    id=f"{slab.id}.{room.id}",
                    slab=slab.id,
                    room=room.id,
                    room_name=room.name,
                    level=sl_level,
                    span_x_mm=round(a, 1),
                    span_y_mm=round(b, 1),
                    thickness_mm=h,
                    load_kN_m2=round(load, 3),
                    deflection_mm=round(w, 4),
                    navier_mm=round(w_navier, 4),
                    limit_mm=round(limit, 2),
                    margin=round(limit / w, 3) if w > 0 else float("inf"),
                    method=method,  # type: ignore[arg-type]
                    elements=elements,
                    sources=sources,
                )
            )
    return SlabChecks(
        plan_uri=plan_uri,
        pack=pack.path.parent.name,
        structure_sha256=pack.sha256,
        illustrative=pack.illustrative,
        material={"name": pack.data.get("concrete", {}).get("name"), "E_MPa": s.E, "nu": s.nu},
        panels=panels,
        skipped=skipped,
        solver_version=version,
    )


def calculix_solver() -> "Solver | None":
    from edp_b6_solvers import calculix

    if calculix.ccx_path() is None:
        return None

    def solve(a: float, b: float, h: float, q: float, s: Settings) -> tuple[float, int, str | None]:
        m = panel_mesh(a, b, h, s)
        mesh = calculix.Mesh(nodes=m.nodes, elements=m.elements, sets={}, quality={})
        res = calculix.run_ccx(deck(m, s, q), mesh, s.timeout)
        return res.max_displacement, len(m.elements), res.extra.get("version")

    return solve
