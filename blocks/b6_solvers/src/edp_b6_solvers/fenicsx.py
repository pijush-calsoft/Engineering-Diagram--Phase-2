"""FEniCSx connector: solve block 6's linear static problem with DOLFINx in its own process.

OD-3 (decided 2026-11-24, "all solver") and plan §4.2 block 6 name FEniCSx beside CalculiX and
Code_Aster. DOLFINx, FFCx and UFL are LGPL-3.0-or-later; they run only as a separate process
(``fenicsx_solve.py`` in its own conda environment), like Gmsh and CalculiX (plan §9). The conda-forge
win-64 build of DOLFINx 0.11 has no PETSc, so the linear system is solved with SciPy (BSD-3-Clause)
in that process. It is found through a setting, like the other solvers (setup guide §3a):

- ``EDP_FENICSX_PYTHON``: a Python that has conda-forge ``fenics-dolfinx``, or ``tools/conda-fenicsx``.

The problem is the one ``calculix.write_inp`` writes, on the same mesh: second-order tetrahedra,
isotropic linear elasticity, the fixed nodes clamped in x, y and z, and the loads as nodal forces
added to the right-hand side (what CalculiX's ``*CLOAD`` does). DOLFINx takes the mesh as a P2
geometry, so each C3D10 element is reordered into DOLFINx's (Basix) node order
(``CCX_TO_DOLFINX``) and the displacement space is vector P2 on it: the same nodes as the C3D10 mesh.

Connector settings (OD-75, starting values, not plan values):

- stiffness quadrature degree 2 (4 points), the rule CalculiX uses for C3D10;
- von Mises stress evaluated at the same 4 points in every element, the peak taken over them, as
  ``calculix.parse_dat`` does with CalculiX's integration-point stresses;
- linear solver: SciPy's direct sparse LU (SuperLU); only if it runs out of memory, Jacobi-
  preconditioned conjugate gradients to a relative tolerance of 1e-10;
- on Windows without Visual C++, FFCx's just-in-time C compiler is the environment's MinGW-w64 GCC
  (conda-forge ``gcc_win-64``), and Intel MPI runs one process over its TCP provider.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from edp_b6_solvers import process
from edp_b6_solvers.calculix import REPO_TOOLS, Mesh, Results, SolverUnavailableError, _first

SOLVER_SCRIPT = Path(__file__).with_name("fenicsx_solve.py")

# Mid-edge nodes by the two corners they sit between (0-based local corner numbers).
# CalculiX/Abaqus C3D10: nodes 5..10 on edges 1-2, 2-3, 3-1, 1-4, 2-4, 3-4 (CalculiX manual, C3D10).
CCX_EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
# DOLFINx P2 tetrahedron: Basix reference edges in this order (Basix cell topology).
DOLFINX_EDGES = ((2, 3), (1, 3), (1, 2), (0, 3), (0, 2), (0, 1))
QUADRATURE_DEGREE = 2  # OD-75: the 4-point rule of C3D10
CG_RTOL = 1e-10  # OD-75: iterative fallback only


def _edge_order(source: tuple[tuple[int, int], ...], target: tuple[tuple[int, int], ...]) -> list[int]:
    """Position in a ``source``-ordered 10-node tetrahedron of each node in ``target`` order."""
    where = {frozenset(e): 4 + i for i, e in enumerate(source)}
    return [0, 1, 2, 3, *(where[frozenset(e)] for e in target)]


CCX_TO_DOLFINX = _edge_order(CCX_EDGES, DOLFINX_EDGES)  # [0, 1, 2, 3, 9, 8, 5, 7, 6, 4]


def to_dolfinx(element_nodes: list[int]) -> list[int]:
    """One C3D10 connectivity (10 node ids, no element id) in DOLFINx's P2 node order."""
    if len(element_nodes) != 10:
        raise ValueError(f"a second-order tetrahedron has 10 nodes, got {len(element_nodes)}")
    return [element_nodes[k] for k in CCX_TO_DOLFINX]


def fenicsx_python() -> Path | None:
    env = os.environ.get("EDP_FENICSX_PYTHON", "").strip()
    if env:
        return Path(env) if Path(env).is_file() else None
    return _first(
        REPO_TOOLS / "conda-fenicsx" / "python.exe", REPO_TOOLS / "conda-fenicsx" / "bin" / "python"
    )


def _env(py: Path) -> dict[str, str]:
    """PATH with the conda environment's DLL and compiler folders (DOLFINx compiles its forms with
    the environment's MinGW-w64 GCC at run time: FFCx just-in-time compilation), and Intel MPI's
    settings for a single process."""
    env = dict(os.environ)
    root = py.parent
    extra = [root, root / "Library" / "bin", root / "Scripts", root / "bin"]
    env["PATH"] = os.pathsep.join([str(p) for p in extra if p.is_dir()] + [env.get("PATH", "")])
    if (root / "Library" / "bin" / "impi.dll").is_file():
        # conda-forge Intel MPI run without mpiexec: its default fabric probe fails on a
        # workstation; the TCP provider initialises (OD-75).
        env.setdefault("I_MPI_ROOT", str(root / "Library"))
        env.setdefault("FI_PROVIDER", "tcp")
    return env


def write_job(
    mesh: Mesh,
    E: float,
    nu: float,
    fixed: list[int],
    loads: dict[int, tuple[float, float, float]],
) -> dict[str, Any]:
    """The job ``fenicsx_solve.py`` reads: the same data ``calculix.write_inp`` puts in a deck."""
    ids = sorted(mesh.nodes)
    return {
        "node_ids": ids,
        "x": [list(mesh.nodes[n]) for n in ids],
        "element_ids": [e[0] for e in mesh.elements],
        "cells": [to_dolfinx(e[1:]) for e in mesh.elements],
        "E": E,
        "nu": nu,
        "fixed": sorted(fixed),
        "loads": {str(n): list(f) for n, f in sorted(loads.items())},
        "quadrature_degree": QUADRATURE_DEGREE,
        "cg_rtol": CG_RTOL,
    }


def run_fenicsx(job: dict[str, Any], mesh: Mesh, timeout: float) -> Results:
    """Solve a ``write_job`` problem with DOLFINx; the same call style and ``Results`` as
    ``calculix.run_ccx(write_inp(...), mesh, timeout)``.

    ``max_point`` is the centroid of the peak element's corners, as ``run_ccx`` gives it; the
    integration point itself is in ``extra["max_quadrature_point"]``.
    """
    py = fenicsx_python()
    if py is None:
        raise SolverUnavailableError(
            "FEniCSx not found: set EDP_FENICSX_PYTHON to a Python with conda-forge fenics-dolfinx"
        )
    with tempfile.TemporaryDirectory(prefix="edp-fenicsx-") as tmp:
        work = Path(tmp)
        job_file = work / "job.json"
        out = work / "out.json"
        data = dict(job)
        data["out"] = str(out)
        data["cache_dir"] = str(work / "jit")
        job_file.write_text(json.dumps(data), encoding="utf-8")
        # The solver and any compiler it starts (FFCx JIT) are killed on timeout (process.run_tree).
        proc = process.run_tree(
            [str(py), "-I", str(SOLVER_SCRIPT), str(job_file)], cwd=work, env=_env(py), timeout=timeout
        )
        if proc.returncode != 0 or not out.exists():
            tail = " ".join((proc.stderr + proc.stdout).split())[-600:]
            raise RuntimeError(f"FEniCSx failed (exit code {proc.returncode}): {tail}")
        res = json.loads(out.read_text(encoding="utf-8"))
    e_max = int(res["max_element"])
    element = next(e for e in mesh.elements if e[0] == e_max)
    corners = [mesh.nodes[n] for n in element[1:5]]
    point = tuple(sum(c[i] for c in corners) / 4 for i in range(3))
    extra = {k: v for k, v in res.items() if k not in ("max_von_mises", "max_element", "max_displacement")}
    extra["version"] = res.get("dolfinx_version")
    return Results(
        max_von_mises=float(res["max_von_mises"]),
        max_element=e_max,
        max_point=(point[0], point[1], point[2]),
        max_displacement=float(res["max_displacement"]),
        max_displacement_node=int(res["max_displacement_node"]),
        log_tail=(proc.stdout + proc.stderr)[-400:],
        extra=extra,
    )
