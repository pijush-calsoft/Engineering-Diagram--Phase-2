"""Mesh quality check for block 6 (and block 7, which meshes through block 6's connector).

Second-order tetrahedra are curved: Gmsh places the mid-edge nodes on the curved surfaces (the bores),
and near a small or thin feature that can fold an element over, so its Jacobian changes sign (an
inverted element, minimum scaled Jacobian at or below zero). CalculiX then either stops with
"nonpositive jacobian" or, when the sign change falls between the integration points, solves on an
element with a wrong stiffness. Seen on block 6's own mesh of drawing con-iso-base_plate-006
(minimum scaled Jacobian -0.03; mesh convergence study, 2026-11-26) and on stretched solids in block 7.

Two measures, in this order:

1. Gmsh's high-order optimiser (``Mesh.HighOrderOptimize``, ``HIGH_ORDER_OPTIMIZE``) is on for every
   mesh. Mode 1 moves only the nodes of elements whose scaled Jacobian is below Gmsh's threshold
   (``Mesh.HighOrderThresholdMin``, Gmsh default 0.1), so a mesh without poor elements comes out
   unchanged. Measured 2026-11-27: on 006 it removed the three inverted elements (minimum scaled
   Jacobian -0.03 to 0.30) and the peak von Mises stress stayed 33.94 MPa; on the demo plate 003 the
   mesh, the peak (986.25 MPa) and the margin (0.36) were unchanged.
2. If the minimum scaled Jacobian is still at or below zero, the solid is re-meshed with the element
   sizes times the next factor in ``REMESH_FACTORS`` (``mesh_checked``); the factor used and every
   attempt are recorded. If no factor gives a valid mesh, ``InvalidMeshError`` carries every attempt;
   block 6 then solves on its own-size mesh and raises a ``review`` flag.

``REMESH_FACTORS`` and ``HIGH_ORDER_OPTIMIZE`` are starting values, not plan values (OD-57, OD-65):
the plan asks for "meshes with quality checks" (Phase 5) and gives no rule.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from edp_b6_solvers import calculix

# Starting values, not plan values (OD-57, OD-65).
HIGH_ORDER_OPTIMIZE = 1  # Gmsh Mesh.HighOrderOptimize: 1 = optimise the poor high-order elements only
REMESH_FACTORS = (1.0, 0.95, 0.9)  # element-size factors tried, in order, while elements are inverted
MeshFn = Callable[[float, float], calculix.Mesh]  # (size_max, size_min) -> mesh


def min_jacobian(mesh: calculix.Mesh) -> float | None:
    value = mesh.quality.get("min_scaled_jacobian") if mesh.quality else None
    return None if value is None else float(value)


def is_valid(mesh: calculix.Mesh) -> bool:
    """No inverted element (a mesh without a quality record is taken as valid)."""
    worst = min_jacobian(mesh)
    return worst is None or worst > 0


@dataclass
class MeshCheck:
    """The mesh to solve on, the size factor it was made with, and every attempt."""

    mesh: calculix.Mesh
    factor: float
    attempts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def remeshed(self) -> bool:
        return len(self.attempts) > 1

    def summary(self) -> dict[str, Any]:
        return {
            "high_order_optimize": HIGH_ORDER_OPTIMIZE,
            "size_factor": self.factor,
            "attempts": self.attempts,
        }


class InvalidMeshError(RuntimeError):
    """Every element-size factor in ``REMESH_FACTORS`` gave a mesh with inverted elements."""

    def __init__(self, first: calculix.Mesh, attempts: list[dict[str, Any]]) -> None:
        worst = min((a["min_scaled_jacobian"] for a in attempts), default=float("nan"))
        super().__init__(
            f"inverted elements (min scaled Jacobian down to {worst:.3g}) at every element-size factor "
            f"{tuple(a['size_factor'] for a in attempts)}"
        )
        self.first = first  # the mesh at factor 1.0, the caller's own sizes
        self.attempts = attempts


def check(mesh_fn: MeshFn, size_max: float, size_min: float) -> MeshCheck:
    """Mesh with the given sizes; while any element is inverted, re-mesh with the sizes times the next
    factor in ``REMESH_FACTORS``. Raises ``InvalidMeshError`` when no factor gives a valid mesh."""
    attempts: list[dict[str, Any]] = []
    first: calculix.Mesh | None = None
    for factor in REMESH_FACTORS:
        mesh = mesh_fn(size_max * factor, size_min * factor)
        first = first or mesh
        attempts.append(
            {
                "size_factor": factor,
                "elements": int(mesh.quality.get("elements", len(mesh.elements))) if mesh.quality else 0,
                "min_scaled_jacobian": min_jacobian(mesh),
            }
        )
        if is_valid(mesh):
            return MeshCheck(mesh, factor, attempts)
    assert first is not None
    raise InvalidMeshError(first, attempts)


def mesh_checked(mesh_fn: MeshFn, size_max: float, size_min: float) -> tuple[calculix.Mesh, float]:
    """``check`` returning the mesh and the size factor used (block 7's interface)."""
    result = check(mesh_fn, size_max, size_min)
    return result.mesh, result.factor


def stretch_mesh(mesh: calculix.Mesh, z_scale: float) -> calculix.Mesh:
    """The mesh stretched along z about z = 0, as Gmsh stretches the solid (``gmsh_mesh.py``).

    An affine map with a positive determinant cannot invert an element, mid-edge nodes on surfaces
    whose axes run along z stay on them, and the node sets stay valid."""
    return calculix.Mesh(
        nodes={n: (x, y, z * z_scale) for n, (x, y, z) in mesh.nodes.items()},
        elements=mesh.elements,
        sets=mesh.sets,
        quality={**mesh.quality, "stretched_after_meshing": z_scale},
    )
