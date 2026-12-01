"""Solve block 6's linear static problem with DOLFINx. Runs in its own Python process (the
FEniCSx conda environment), never imported by the platform.

DOLFINx is LGPL-3.0-or-later, so it runs as a separate process (plan §9); this file imports only
dolfinx, basix, ufl, mpi4py, numpy, scipy, cffi and the standard library (the conda-forge win-64
DOLFINx has no PETSc, so SciPy solves the linear system). Usage:
``python -I fenicsx_solve.py <job.json>``; the job is written by ``fenicsx.write_job``:

- ``node_ids``, ``x``: node ids and coordinates (mm);
- ``element_ids``, ``cells``: 10-node tetrahedra in DOLFINx's P2 node order (node ids);
- ``E`` (MPa), ``nu``; ``fixed``: node ids clamped in x, y and z; ``loads``: {node id: [fx, fy, fz]} (N);
- ``quadrature_degree``, ``cg_rtol``: connector settings (OD-75); ``out``; ``cache_dir`` (JIT cache).

Output JSON: peak von Mises stress over the quadrature points of every element (MPa), its
element id and point, peak displacement magnitude (mm) and its node id, the linear solver used,
versions and timings.

On Windows without Visual C++, FFCx compiles the forms with the environment's MinGW-w64 GCC:
setuptools is told so through a ``setup.cfg`` in the working directory (cffi reads it).
"""

import json
import os
import shutil
import sys
import time

TIMES: dict[str, float] = {}


def _use_mingw_if_no_msvc() -> str:
    """Point setuptools (through cffi) at MinGW-w64 GCC when Visual C++ is not on PATH (Windows)."""
    if os.name != "nt" or shutil.which("cl"):
        return "default"
    # A bare name on PATH: setuptools splits CC with POSIX shell rules, which eat Windows backslashes.
    gcc = os.environ.get("CC") or next(
        (n for n in ("x86_64-w64-mingw32-gcc", "gcc") if shutil.which(n)), None
    )
    if not gcc:
        return "default"
    os.environ.setdefault("CC", gcc)
    # cffi builds in FFCx's cache folder, so the setting goes through DIST_EXTRA_CONFIG, which
    # setuptools reads wherever the build runs.
    cfg = os.path.abspath("edp-jit-build.cfg")
    with open(cfg, "w", encoding="utf-8") as f:
        f.write("[build_ext]\ncompiler = mingw32\n")
    os.environ["DIST_EXTRA_CONFIG"] = cfg

    # FFCx passes MSVC's C17 switch on Windows; GCC spells it -std=c17. DOLFINx itself is built
    # with Visual C++, which has no C99 complex numbers, so its ufcx.h structs leave out the complex
    # kernels; GCC must leave them out too (__STDC_NO_COMPLEX__) or the struct layouts differ.
    import cffi  # type: ignore[import-not-found,import-untyped,unused-ignore]

    set_source = cffi.FFI.set_source

    def set_source_gcc(self, module_name, source, source_extension=".c", **kwds):  # type: ignore[no-untyped-def]
        args = ["-std=c17" if a == "-std:c17" else a for a in kwds.get("extra_compile_args", [])]
        kwds["extra_compile_args"] = [*args, "-D__STDC_NO_COMPLEX__"]
        return set_source(self, module_name, source, source_extension, **kwds)

    cffi.FFI.set_source = set_source_gcc  # type: ignore[method-assign]
    return f"mingw32 ({gcc})"


def main(job_path: str) -> int:
    t0 = time.perf_counter()
    with open(job_path, encoding="utf-8") as f:
        job = json.load(f)
    compiler = _use_mingw_if_no_msvc()

    import basix  # type: ignore[import-not-found,import-untyped,unused-ignore]
    import basix.ufl  # type: ignore[import-not-found,import-untyped,unused-ignore]
    import dolfinx  # type: ignore[import-not-found,import-untyped,unused-ignore]
    import numpy as np
    import scipy  # type: ignore[import-not-found,import-untyped,unused-ignore]
    import ufl  # type: ignore[import-not-found,import-untyped,unused-ignore]
    from mpi4py import MPI  # type: ignore[import-not-found,import-untyped,unused-ignore]

    TIMES["import_s"] = time.perf_counter() - t0
    comm = MPI.COMM_SELF
    node_ids = np.asarray(job["node_ids"], dtype=np.int64)
    index = {int(n): i for i, n in enumerate(node_ids)}
    x = np.asarray(job["x"], dtype=np.float64)
    cells = np.asarray([[index[int(n)] for n in c] for c in job["cells"]], dtype=np.int64)
    element_ids = np.asarray(job["element_ids"], dtype=np.int64)

    t = time.perf_counter()
    # Equispaced P2 coordinate element, as dolfinx.io.gmsh builds it for 10-node tetrahedra.
    coord = ufl.Mesh(
        basix.ufl.element("Lagrange", "tetrahedron", 2, basix.LagrangeVariant.equispaced, shape=(3,))
    )
    mesh = dolfinx.mesh.create_mesh(comm, cells, coord, x)
    TIMES["mesh_s"] = time.perf_counter() - t

    # Geometry node -> input node; geometry node -> displacement dof (vector P2 on P2 geometry: the
    # same nodes, matched cell by cell; checked on the coordinates below).
    geo_input = np.asarray(mesh.geometry.input_global_indices, dtype=np.int64)
    V = dolfinx.fem.functionspace(mesh, ("Lagrange", 2, (3,)))
    gdofmap = np.asarray(mesh.geometry.dofmaps[0])
    vdofmap = np.asarray(V.dofmap.list)
    dof_of_geo = np.full(len(geo_input), -1, dtype=np.int64)
    dof_of_geo[gdofmap.ravel()] = vdofmap.ravel()
    geo_of_dof = np.full(V.dofmap.index_map.size_local, -1, dtype=np.int64)
    geo_of_dof[dof_of_geo] = np.arange(len(dof_of_geo))
    dof_xyz = V.tabulate_dof_coordinates()[: V.dofmap.index_map.size_local]
    node_err = float(np.abs(dof_xyz[dof_of_geo] - x[geo_input]).max())
    if node_err > 1e-9 * max(1.0, float(np.abs(x).max())):
        raise RuntimeError(f"dof and mesh nodes do not match (max distance {node_err:g} mm)")
    dof_of_input = np.empty(len(node_ids), dtype=np.int64)
    dof_of_input[geo_input] = dof_of_geo

    E, nu = float(job["E"]), float(job["nu"])
    mu = E / (2 * (1 + nu))
    lmbda = E * nu / ((1 + nu) * (1 - 2 * nu))

    def sigma(w):  # type: ignore[no-untyped-def]
        eps = ufl.sym(ufl.grad(w))
        return 2 * mu * eps + lmbda * ufl.tr(eps) * ufl.Identity(3)

    q = int(job["quadrature_degree"])
    u, v = ufl.TrialFunction(V), ufl.TestFunction(V)
    dx = ufl.Measure("dx", domain=mesh, metadata={"quadrature_degree": q})
    a = dolfinx.fem.form(ufl.inner(sigma(u), ufl.sym(ufl.grad(v))) * dx, jit_options=_jit(job))

    fixed_dofs = np.unique(dof_of_input[[index[int(n)] for n in job["fixed"]]]).astype(np.int32)
    bc = dolfinx.fem.dirichletbc(np.zeros(3, dtype=np.float64), fixed_dofs, V)

    # Stiffness with the clamped rows and columns replaced by the identity; the right-hand side is
    # the nodal forces alone (as CalculiX's *CLOAD), zero on the clamped components.
    t = time.perf_counter()
    A = dolfinx.fem.assemble_matrix(a, bcs=[bc]).to_scipy()
    rhs = np.zeros(A.shape[0])
    for n, f in job["loads"].items():
        d = int(dof_of_input[index[int(n)]])
        rhs[3 * d : 3 * d + 3] += np.asarray(f, dtype=np.float64)
    clamped = (3 * fixed_dofs[:, None] + np.arange(3)).ravel()
    rhs[clamped] = 0.0
    TIMES["assemble_s"] = time.perf_counter() - t

    t = time.perf_counter()
    uh = dolfinx.fem.Function(V)
    sol, solver_used = _solve(A, rhs, float(job["cg_rtol"]))
    uh.x.array[: len(sol)] = sol
    uh.x.scatter_forward()
    TIMES["solve_s"] = time.perf_counter() - t

    t = time.perf_counter()
    disp = np.linalg.norm(uh.x.array[: 3 * len(geo_of_dof)].reshape(-1, 3), axis=1)
    d_max = int(np.argmax(disp))
    node_max = int(node_ids[geo_input[geo_of_dof[d_max]]])

    # Von Mises at the quadrature points of the stiffness rule (OD-75), every element.
    points, _ = basix.make_quadrature(basix.CellType.tetrahedron, q)
    s = sigma(uh)
    dev = s - ufl.tr(s) / 3 * ufl.Identity(3)
    vm = ufl.sqrt(1.5 * ufl.inner(dev, dev))
    expr = dolfinx.fem.Expression(vm, points, jit_options=_jit(job))
    ncells = mesh.topology.index_map(3).size_local
    values = np.asarray(expr.eval(mesh, np.arange(ncells, dtype=np.int32))).reshape(ncells, len(points))
    c_max, p_max = np.unravel_index(int(np.argmax(values)), values.shape)
    original = np.asarray(mesh.topology.original_cell_index, dtype=np.int64)
    xq = _physical_point(mesh, gdofmap[c_max], points[p_max], np)
    TIMES["stress_s"] = time.perf_counter() - t
    TIMES["total_s"] = time.perf_counter() - t0

    out = {
        "max_von_mises": float(values[c_max, p_max]),
        "max_element": int(element_ids[original[c_max]]),
        "max_quadrature_point": [float(c) for c in xq],
        "max_displacement": float(disp[d_max]),
        "max_displacement_node": node_max,
        "quadrature_points_per_element": len(points),
        "dofs": 3 * len(geo_of_dof),
        "linear_solver": solver_used,
        "jit_compiler": compiler,
        "dolfinx_version": dolfinx.__version__,
        "scipy_version": scipy.__version__,
        "seconds": {k: round(val, 3) for k, val in TIMES.items()},
    }
    with open(job["out"], "w", encoding="utf-8") as f:
        json.dump(out, f)
    return 0


def _jit(job: dict) -> dict:
    return {"cache_dir": job["cache_dir"]} if job.get("cache_dir") else {}


def _physical_point(mesh, cell_nodes, ref, np):  # type: ignore[no-untyped-def]
    """Physical coordinates of a reference point in a P2 cell (the P2 shape functions there)."""
    import basix  # type: ignore[import-not-found,import-untyped,unused-ignore]

    p2 = basix.create_element(
        basix.ElementFamily.P, basix.CellType.tetrahedron, 2, basix.LagrangeVariant.equispaced
    )
    phi = p2.tabulate(0, np.asarray([ref], dtype=np.float64))[0, 0, :, 0]
    return (phi @ mesh.geometry.x[cell_nodes]).tolist()


def _solve(A, rhs, rtol):  # type: ignore[no-untyped-def]
    """Direct sparse LU (SuperLU, SciPy); Jacobi-preconditioned conjugate gradients only if the
    factorisation runs out of memory (OD-75)."""
    import numpy as np
    from scipy.sparse.linalg import cg, spsolve  # type: ignore[import-not-found,import-untyped,unused-ignore]

    A = A.tocsc()
    try:
        x = spsolve(A, rhs, permc_spec="MMD_AT_PLUS_A")
        residual = float(np.linalg.norm(A @ x - rhs) / max(np.linalg.norm(rhs), 1e-300))
        return x, {"method": "lu-superlu", "relative_residual": residual}
    except MemoryError:
        pass
    diag = A.diagonal()
    from scipy.sparse.linalg import LinearOperator  # type: ignore[import-not-found,import-untyped,unused-ignore]

    M = LinearOperator(A.shape, matvec=lambda r: r / diag)
    iterations = [0]

    def count(_x):  # type: ignore[no-untyped-def]
        iterations[0] += 1

    x, info = cg(A, rhs, rtol=rtol, maxiter=20 * A.shape[0], M=M, callback=count)
    if info != 0:
        raise RuntimeError(f"conjugate gradients did not converge (info {info})")
    residual = float(np.linalg.norm(A @ x - rhs) / max(np.linalg.norm(rhs), 1e-300))
    return x, {"method": "cg-jacobi", "iterations": iterations[0], "relative_residual": residual}


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
