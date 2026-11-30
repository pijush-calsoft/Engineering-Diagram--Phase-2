import json
import subprocess

import pytest

from edp_b6_solvers import calculix, fenicsx

FENICSX = fenicsx.fenicsx_python() is not None
GMSH = calculix.gmsh_python() is not None
needs_fenicsx = pytest.mark.skipif(
    not (FENICSX and GMSH), reason="FEniCSx or Gmsh not installed (setup guide)"
)

# Basix's P2 tetrahedron on the reference cell (0,0,0), (1,0,0), (0,1,0), (0,0,1): vertices, then
# the midpoints of edges (2,3), (1,3), (1,2), (0,3), (0,2), (0,1). Written out here, not derived
# from the connector's tables, so the mapping is checked against an independent statement.
BASIX_P2_TET = [
    (0, 0, 0),
    (1, 0, 0),
    (0, 1, 0),
    (0, 0, 1),
    (0, 0.5, 0.5),
    (0.5, 0, 0.5),
    (0.5, 0.5, 0),
    (0, 0, 0.5),
    (0, 0.5, 0),
    (0.5, 0, 0),
]


def c3d10_reference() -> dict[int, tuple[float, float, float]]:
    """CalculiX C3D10 on the reference cell, nodes 1-10: corners, then mid-edge nodes on edges
    1-2, 2-3, 3-1, 1-4, 2-4, 3-4 (CalculiX manual, element C3D10)."""
    c = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
    edges = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]
    mids = [tuple((c[i][k] + c[j][k]) / 2 for k in range(3)) for i, j in edges]
    return {n + 1: p for n, p in enumerate([*c, *mids])}


def test_c3d10_nodes_map_to_dolfinx_p2_order():
    nodes = c3d10_reference()
    mapped = fenicsx.to_dolfinx(list(range(1, 11)))
    assert [nodes[n] for n in mapped] == [tuple(float(v) for v in p) for p in BASIX_P2_TET]
    assert fenicsx.CCX_TO_DOLFINX == [0, 1, 2, 3, 9, 8, 5, 7, 6, 4]
    with pytest.raises(ValueError):
        fenicsx.to_dolfinx([1, 2, 3, 4])


def test_job_carries_the_calculix_problem():
    mesh = calculix.Mesh(
        nodes=c3d10_reference(), elements=[[7, *range(1, 11)]], sets={}, quality={"elements": 1}
    )
    job = fenicsx.write_job(mesh, 210000.0, 0.3, [3, 1, 2], {4: (0.0, 0.0, 5.0)})
    assert job["node_ids"] == list(range(1, 11)) and job["element_ids"] == [7]
    assert job["cells"] == [[1, 2, 3, 4, 10, 9, 6, 8, 7, 5]]
    assert job["fixed"] == [1, 2, 3] and job["loads"] == {"4": [0.0, 0.0, 5.0]}
    assert (job["quadrature_degree"], job["E"], job["nu"]) == (2, 210000.0, 0.3)
    json.dumps(job)  # the job goes to the solver process as JSON


def test_missing_fenicsx_is_reported_as_unavailable(monkeypatch, tmp_path):
    monkeypatch.setenv("EDP_FENICSX_PYTHON", str(tmp_path / "no-python.exe"))
    assert fenicsx.fenicsx_python() is None
    mesh = calculix.Mesh(nodes={}, elements=[], sets={}, quality={})
    with pytest.raises(calculix.SolverUnavailableError):
        fenicsx.run_fenicsx(fenicsx.write_job(mesh, 1.0, 0.3, [], {}), mesh, timeout=10)


@pytest.mark.skipif(not FENICSX, reason="FEniCSx not installed (setup guide)")
def test_mapping_matches_the_installed_basix():
    py = fenicsx.fenicsx_python()
    code = (
        "import basix, json; e = basix.create_element(basix.ElementFamily.P, basix.CellType.tetrahedron, 2); "
        "print(json.dumps(e.points.tolist()))"
    )
    proc = subprocess.run(
        [str(py), "-I", "-c", code],
        capture_output=True,
        text=True,
        timeout=300,
        env=fenicsx._env(py),
        check=True,
    )
    points = json.loads(proc.stdout)
    assert [c for p in points for c in p] == pytest.approx([float(c) for p in BASIX_P2_TET for c in p])


def _cantilever(tmp_path):
    import cadquery as cq

    L, b = 200.0, 20.0
    step = tmp_path / "bar.step"
    cq.exporters.export(cq.Workplane("XY").box(L, b, b, centered=False), str(step))
    mesh = calculix.mesh_step(step, 4.0, 2.0, timeout=300)
    fixed = [n for n, p in mesh.nodes.items() if abs(p[0]) < 1e-6]
    tip = [n for n, p in mesh.nodes.items() if abs(p[0] - L) < 1e-6]
    return mesh, fixed, tip, L, b


@needs_fenicsx
def test_fenicsx_cantilever_benchmark_within_three_percent(tmp_path):
    """AC-P5-01 for the FEniCSx connector: the same case as CalculiX's benchmark gate.

    A 200 x 20 x 20 mm steel cantilever, fixed at x = 0, 1 kN down at the free end. Reference tip
    deflection from Timoshenko beam theory: F L^3 / (3 E I) + F L / (k G A), k = 5/6.
    """
    E, nu, F = 210000.0, 0.3, 1000.0
    mesh, fixed, tip, L, b = _cantilever(tmp_path)
    loads = {n: (0.0, 0.0, -F / len(tip)) for n in tip}
    result = fenicsx.run_fenicsx(fenicsx.write_job(mesh, E, nu, fixed, loads), mesh, timeout=900)
    inertia, area, shear = b**4 / 12, b * b, E / (2 * (1 + nu))
    reference = F * L**3 / (3 * E * inertia) + F * L / (5 / 6 * shear * area)
    assert result.max_displacement == pytest.approx(reference, rel=0.03)
    assert result.max_displacement_node in tip
    assert result.extra["version"]


@needs_fenicsx
@pytest.mark.skipif(calculix.ccx_path() is None, reason="CalculiX not installed (setup guide)")
def test_fenicsx_matches_calculix_on_the_same_mesh(tmp_path):
    """Same mesh, same loads, same 4-point rule: the two connectors solve the same discrete problem."""
    E, nu, F = 210000.0, 0.3, 1000.0
    mesh, fixed, tip, _, _ = _cantilever(tmp_path)
    loads = {n: (0.0, 0.0, -F / len(tip)) for n in tip}
    fx = fenicsx.run_fenicsx(fenicsx.write_job(mesh, E, nu, fixed, loads), mesh, timeout=900)
    ccx = calculix.run_ccx(calculix.write_inp(mesh, E, nu, fixed, loads), mesh, timeout=600)
    assert fx.max_displacement == pytest.approx(ccx.max_displacement, rel=1e-3)
    assert fx.max_von_mises == pytest.approx(ccx.max_von_mises, rel=0.01)
