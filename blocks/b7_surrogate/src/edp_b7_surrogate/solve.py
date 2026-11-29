"""CalculiX solves for the DoE, through block 6's connector code (nothing copied from block 6).

Each point runs block 6's own pieces: Gmsh meshing with block 6's quality check (``mesh_check``:
Gmsh's high-order optimiser, then a re-mesh with smaller elements while any element is inverted),
block 6's boundary conditions (``SolverConnectors._uplift``) and the material card for that thickness
(``packs.material``). The thickness is varied by stretching along z, in one of two ways chosen by the
domain pack's ``doe.json`` (``solver.mesh_method``, a starting value, OD-65):

- ``one_mesh``: the block 5 solid is meshed once, unstretched, with block 6's element-size rule for the
  run's thickness (``mesh_sizes``, OD-57) and the same quality check, so at the run's own thickness it
  is block 6's mesh. Each point stretches that mesh along z (``mesh_check.stretch_mesh``). All points
  share one mesh topology, so the peak at the fixed bore edge (a singular, mesh-sensitive value, OD-57)
  is read on the same elements at every thickness and varies smoothly with it. An affine stretch
  cannot invert an element, mid-edge nodes on the bores stay on them (their axes run along z), and the
  mesher's node sets stay valid. The cost: the element size along z is the in-plane size times the
  stretch, so away from the run's thickness the mesh departs from block 6's size rule for that
  thickness (coarser through the thickness above it, finer below).
- ``per_thickness``: each point meshes the stretched solid (``calculix.mesh_step(..., z_scale=...)``)
  with block 6's size rule for its own thickness, so each point is what block 6 computes when re-run
  at that thickness, at the price of mesh scatter between points. If every re-mesh factor still gives
  inverted elements, the unstretched solid is meshed with the same sizes and the mesh is stretched.

Stretching along z gives a plate of exactly the new thickness only when the solid is prismatic along
z with its holes running through. Each mesh is checked: z-extent equal to the thickness, a top face at
the top, and every bore running from the bottom to the top face; otherwise ``NotPrismaticError``.

Node sets: block 6's mesher finds the bores and the top face by surface type before it stretches the
solid and maps them through the stretch. If it still returns empty sets (a surface it could not map),
they are recovered from the mesh itself (``recover_sets``): boundary faces of the tetrahedra on the
plane at the top are the top face; boundary faces that are neither on the top or bottom plane nor on
the outer side planes of the bounding box are the bores. That is only valid for a plate whose outer
sides are planes on its bounding box, which ``check_prismatic`` and the bore check enforce.
"""

import hashlib
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from edp_b6_solvers import calculix, mesh_check, packs
from edp_b6_solvers.block import SolverConnectors, mesh_sizes
from edp_b6_solvers.mesh_check import InvalidMeshError, stretch_mesh

TOL_MM = 1e-3  # geometric tolerance for the prismatic check (mm); far below any mesh size
MESH_METHODS = ("one_mesh", "per_thickness")


class NotPrismaticError(ValueError):
    """The STEP solid is not a plate that is prismatic along z, so z-scaling does not set its thickness."""


@dataclass(frozen=True)
class CaseResult:
    """One CalculiX run of one load case at one thickness."""

    load_case_id: str
    solver_run_id: str
    max_von_mises_MPa: float
    max_displacement_mm: float
    solver_version: str | None = None


@dataclass(frozen=True)
class PointResult:
    """All load cases at one thickness, on one mesh."""

    thickness: float
    z_scale: float
    model_version: str
    seconds: float
    cases: dict[str, CaseResult]
    mesh_elements: int = 0
    sets_recovered: bool = False
    mesh_size_factor: float = 1.0  # below 1 when block 6's sizes gave inverted elements (mesh_check)
    mesh_method: str = "stretched_solid"  # or "stretched_mesh": meshed unstretched, then the mesh stretched


SolveFn = Callable[[float], PointResult]


@dataclass
class SolveContext:
    """Everything a solve function needs; the block builds it, tests may replace the factory."""

    step_file: Path
    step_uri: str
    step_sha256: str
    nominal_thickness: float
    outline: dict[str, float]
    holes: list[float]
    load_cases: list[dict[str, Any]]
    youngs_modulus: Callable[[float], tuple[float, float]]  # thickness -> (E, nu)
    timeout: float
    mesh_method: str = "per_thickness"
    extra: dict[str, Any] = field(default_factory=dict)

    def model_version(self, z_scale: float) -> str:
        return f"{self.step_uri}#sha256={self.step_sha256[:16]}#z_scale={z_scale:.6g}"


def step_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Tetrahedron faces in C3D10 node positions (0-based): corners first, then the three mid-edge nodes
# (C3D10 order: 4 = 1-2, 5 = 2-3, 6 = 3-1, 7 = 1-4, 8 = 2-4, 9 = 3-4).
_FACES = (
    ((0, 1, 2), (4, 5, 6)),
    ((0, 1, 3), (4, 8, 7)),
    ((1, 2, 3), (5, 9, 8)),
    ((0, 2, 3), (6, 9, 7)),
)


def boundary_faces(mesh: calculix.Mesh) -> list[tuple[tuple[int, int, int], tuple[int, int, int]]]:
    """Faces used by exactly one element: (corner node ids, mid-edge node ids)."""
    seen: dict[tuple[int, ...], tuple[tuple[int, int, int], tuple[int, int, int]] | None] = {}
    for e in mesh.elements:
        nodes = e[1:]
        for corners, mids in _FACES:
            c = (nodes[corners[0]], nodes[corners[1]], nodes[corners[2]])
            key = tuple(sorted(c))
            if key in seen:
                seen[key] = None
            else:
                seen[key] = (c, (nodes[mids[0]], nodes[mids[1]], nodes[mids[2]]))
    return [f for f in seen.values() if f is not None]


def recover_sets(mesh: calculix.Mesh) -> dict[str, list[int]]:
    """``top`` and ``bores`` node sets from the mesh geometry (see the module docstring)."""
    xs, ys, zs = (sorted({p[i] for p in mesh.nodes.values()}) for i in range(3))
    xmin, xmax, ymin, ymax, zmin, zmax = xs[0], xs[-1], ys[0], ys[-1], zs[0], zs[-1]
    top: set[int] = set()
    bores: set[int] = set()
    for corners, mids in boundary_faces(mesh):
        pts = [mesh.nodes[n] for n in corners]
        nodes = (*corners, *mids)
        if all(abs(p[2] - zmax) <= TOL_MM for p in pts):
            top.update(nodes)
        elif all(abs(p[2] - zmin) <= TOL_MM for p in pts):
            continue
        elif any(
            all(abs(p[i] - bound) <= TOL_MM for p in pts)
            for i, bound in ((0, xmin), (0, xmax), (1, ymin), (1, ymax))
        ):
            continue
        else:
            bores.update(nodes)
    return {"top": sorted(top), "bores": sorted(bores)}


def check_prismatic(mesh: calculix.Mesh, thickness: float) -> None:
    """Raise ``NotPrismaticError`` unless the mesh is a plate of this thickness with through bores."""
    zs = [p[2] for p in mesh.nodes.values()]
    zmin, zmax = min(zs), max(zs)
    if abs((zmax - zmin) - thickness) > TOL_MM:
        raise NotPrismaticError(
            f"mesh z-extent {zmax - zmin:.4f} mm is not the plate thickness {thickness:g} mm: "
            "the solid is not a plate lying in the x-y plane"
        )
    if not mesh.sets.get("top"):
        raise NotPrismaticError("no plane face at the top of the solid")
    bore_z = [mesh.nodes[n][2] for n in mesh.sets.get("bores", [])]
    if not bore_z or abs(min(bore_z) - zmin) > TOL_MM or abs(max(bore_z) - zmax) > TOL_MM:
        raise NotPrismaticError("the bores do not run through the plate along z")


def _mesher(ctx: SolveContext, z_scale: float) -> mesh_check.MeshFn:
    def mesh(size_max: float, size_min: float) -> calculix.Mesh:
        return calculix.mesh_step(
            ctx.step_file,
            size_max,
            size_min,
            ctx.timeout,
            z_scale=z_scale,
            high_order_optimize=mesh_check.HIGH_ORDER_OPTIMIZE,
        )

    return mesh


# Tries at the shared mesh before a failure is kept for every point: the first try and the block's one
# retry of a failed point (block.py ``_solve_all``). Block setting, not a plan value.
ONE_MESH_ATTEMPTS = 2
_PERMANENT_MESH_ERRORS = (InvalidMeshError, NotPrismaticError, calculix.SolverUnavailableError)


def calculix_solver(ctx: SolveContext) -> SolveFn:
    """A solve function backed by Gmsh and CalculiX (block 6 code); ``ctx.mesh_method`` picks the mesh."""
    if ctx.mesh_method not in MESH_METHODS:
        raise ValueError(f"unknown mesh method {ctx.mesh_method!r}; expected one of {MESH_METHODS}")
    lock = threading.Lock()
    shared: dict[str, tuple[calculix.Mesh, float] | Exception] = {}
    attempts = [0]

    def one_mesh() -> tuple[calculix.Mesh, float]:
        """The unstretched mesh with block 6's sizes for the run's thickness, made once for all points.

        A failure that meshing again cannot change (``_PERMANENT_MESH_ERRORS``) is kept, and every point
        reports it. Any other failure (a Gmsh timeout, say) is kept only after ``ONE_MESH_ATTEMPTS``
        tries, so the block's one retry of a failed point can mesh again (review 2026-11-27: the first
        failure was kept for every point and every retry)."""
        with lock:
            if "mesh" not in shared:
                size_max, size_min = mesh_sizes(ctx.nominal_thickness, ctx.holes)
                attempts[0] += 1
                try:
                    shared["mesh"] = mesh_check.mesh_checked(_mesher(ctx, 1.0), size_max, size_min)
                except _PERMANENT_MESH_ERRORS as exc:
                    shared["mesh"] = exc
                except Exception as exc:
                    if attempts[0] >= ONE_MESH_ATTEMPTS:
                        shared["mesh"] = exc
                    raise
            found = shared["mesh"]
        if isinstance(found, Exception):
            raise found
        return found

    def per_thickness(thickness: float, z_scale: float) -> tuple[calculix.Mesh, float, str]:
        size_max, size_min = mesh_sizes(thickness, ctx.holes)
        try:
            mesh, factor = mesh_check.mesh_checked(_mesher(ctx, z_scale), size_max, size_min)
            return mesh, factor, "stretched_solid"
        except InvalidMeshError:
            flat, factor = mesh_check.mesh_checked(_mesher(ctx, 1.0), size_max, size_min)
            return stretch_mesh(flat, z_scale), factor, "stretched_mesh"

    def solve(thickness: float) -> PointResult:
        started = time.perf_counter()
        z_scale = thickness / ctx.nominal_thickness
        if ctx.mesh_method == "one_mesh":
            base, factor = one_mesh()
            mesh, method = stretch_mesh(base, z_scale), "stretched_mesh"
        else:
            mesh, factor, method = per_thickness(thickness, z_scale)
        recovered = False
        if z_scale != 1.0 and (not mesh.sets.get("top") or not mesh.sets.get("bores")):
            mesh.sets = {**mesh.sets, **recover_sets(mesh)}  # a new dict: a shared mesh keeps its sets
            recovered = True
        check_prismatic(mesh, thickness)
        E, nu = ctx.youngs_modulus(thickness)
        outline = {**ctx.outline, "thickness": thickness}
        cases: dict[str, CaseResult] = {}
        for lc in ctx.load_cases:
            fixed, loads, loaded = SolverConnectors._uplift(mesh, outline, lc)
            if not fixed or not loaded:
                raise RuntimeError(f"{lc['id']}: no bore or footprint nodes at thickness {thickness:g} mm")
            result = calculix.run_ccx(calculix.write_inp(mesh, E, nu, fixed, loads), mesh, ctx.timeout)
            cases[lc["id"]] = CaseResult(
                load_case_id=lc["id"],
                solver_run_id=f"ccx-{uuid.uuid4().hex[:10]}",
                max_von_mises_MPa=result.max_von_mises,
                max_displacement_mm=result.max_displacement,
                solver_version=result.extra.get("version"),
            )
        return PointResult(
            thickness=thickness,
            z_scale=z_scale,
            model_version=ctx.model_version(z_scale),
            seconds=round(time.perf_counter() - started, 2),
            cases=cases,
            mesh_elements=len(mesh.elements),
            sets_recovered=recovered,
            mesh_size_factor=factor,
            mesh_method=method,
        )

    return solve


def material_moduli(materials: packs.PackFile, grade: str) -> Callable[[float], tuple[float, float]]:
    def moduli(thickness: float) -> tuple[float, float]:
        card = packs.material(materials, grade, thickness)
        return card.E, card.nu

    return moduli
