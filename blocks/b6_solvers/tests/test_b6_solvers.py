import math

import pytest

from edp_b6_solvers import calculix, mesh_check, packs
from edp_b6_solvers.block import SolverConnectors, mesh_sizes
from edp_contracts import Artifact, BlockRequest, SourceLocator
from edp_contracts.artifacts.design_graph import DesignGraph, DesignNode
from edp_contracts.artifacts.solver_runs import SolverRuns

TOOLS = calculix.ccx_path() is not None and calculix.gmsh_python() is not None
needs_tools = pytest.mark.skipif(not TOOLS, reason="CalculiX or Gmsh not installed (setup guide)")


def test_von_mises_of_uniaxial_and_pure_shear():
    assert calculix.von_mises([100.0, 0, 0, 0, 0, 0]) == pytest.approx(100.0)
    assert calculix.von_mises([0, 0, 0, 50.0, 0, 0]) == pytest.approx(50.0 * math.sqrt(3))


def test_parse_dat_reads_displacements_and_stresses():
    dat = """
 displacements (vx,vy,vz) for set NALL and time  0.1000000E+01

         1  1.000000E-03  0.000000E+00  0.000000E+00
         2  3.000000E-03  4.000000E-03  0.000000E+00

 stresses (elem, integ.pnt.,sxx,syy,szz,sxy,sxz,syz) for set EALL and time  0.1000000E+01

         7   1  1.000000E+02  0.000000E+00  0.000000E+00  0.000000E+00  0.000000E+00  0.000000E+00
         7   2  2.000000E+02  0.000000E+00  0.000000E+00  0.000000E+00  0.000000E+00  0.000000E+00
"""
    disp, stress = calculix.parse_dat(dat)
    assert disp[2] == pytest.approx(5e-3) and stress[7] == pytest.approx(200.0)


def test_material_card_picks_the_yield_for_the_thickness():
    pack = packs.load("construction", "materials.json")
    thin, thick = packs.material(pack, "S355JR", 15.0), packs.material(pack, "s355jr", 25.0)
    assert (thin.fy, thick.fy) == (355.0, 345.0)  # EN 10025-2: t <= 16 and 16 < t <= 40
    assert thin.row.file_id == pack.sha256 and thin.row.handle == "S355JR@t<=16"
    with pytest.raises(packs.PackError):
        packs.material(pack, "S235JR", 10.0)


def test_mesh_size_follows_thickness_and_holes():
    assert mesh_sizes(15.0, [30.0, 30.0]) == (7.5, 1.875)
    assert mesh_sizes(40.0, [18.0]) == (9.0, 2.25)


@needs_tools
def test_cantilever_benchmark_within_three_percent(tmp_path):
    """Connector benchmark gate (plan Phase 5 exit criterion: within 3 % of reference).

    A 200 x 20 x 20 mm steel cantilever, fixed at x = 0, 1 kN down at the free end. Reference
    tip deflection from Timoshenko beam theory: F L^3 / (3 E I) + F L / (k G A), k = 5/6.
    """
    import cadquery as cq

    L, b, E, nu, F = 200.0, 20.0, 210000.0, 0.3, 1000.0
    step = tmp_path / "bar.step"
    cq.exporters.export(cq.Workplane("XY").box(L, b, b, centered=False), str(step))
    mesh = calculix.mesh_step(step, 4.0, 2.0, timeout=300)
    fixed = [n for n, p in mesh.nodes.items() if abs(p[0]) < 1e-6]
    tip = [n for n, p in mesh.nodes.items() if abs(p[0] - L) < 1e-6]
    loads = {n: (0.0, 0.0, -F / len(tip)) for n in tip}
    result = calculix.run_ccx(calculix.write_inp(mesh, E, nu, fixed, loads), mesh, timeout=600)
    inertia, area, shear = b**4 / 12, b * b, E / (2 * (1 + nu))
    reference = F * L**3 / (3 * E * inertia) + F * L / (5 / 6 * shear * area)
    assert result.max_displacement == pytest.approx(reference, rel=0.03)


# ---- mesh quality check (mesh_check) ---------------------------------------------------------


def fake_mesh(worst: float | None, elements: int = 10) -> calculix.Mesh:
    return calculix.Mesh(
        nodes={}, elements=[], sets={}, quality={"elements": elements, "min_scaled_jacobian": worst}
    )


def test_a_mesh_with_inverted_elements_is_remeshed_finer():
    calls: list[tuple[float, float]] = []

    def mesher(size_max, size_min):
        calls.append((size_max, size_min))
        return fake_mesh(-11.2 if len(calls) == 1 else 0.62)  # as at 19.59 mm on the stretched demo plate

    checked = mesh_check.check(mesher, 10.0, 2.5)
    factor = mesh_check.REMESH_FACTORS[1]
    assert checked.factor == factor < 1.0 and checked.remeshed and mesh_check.is_valid(checked.mesh)
    assert calls == [(10.0, 2.5), (10.0 * factor, 2.5 * factor)]
    assert [a["min_scaled_jacobian"] for a in checked.attempts] == [-11.2, 0.62]
    assert checked.summary()["high_order_optimize"] == mesh_check.HIGH_ORDER_OPTIMIZE
    kept = mesh_check.check(lambda a, b: fake_mesh(0.5), 10.0, 2.5)
    assert kept.factor == 1.0 and not kept.remeshed  # a valid mesh is kept
    assert mesh_check.mesh_checked(lambda a, b: fake_mesh(None), 10.0, 2.5)[1] == 1.0  # no quality: valid


def test_no_valid_mesh_raises_with_every_attempt_and_the_first_mesh():
    meshes = [fake_mesh(-0.5 + 0.1 * i, elements=100 + i) for i in range(3)]
    with pytest.raises(mesh_check.InvalidMeshError) as info:
        mesh_check.check(lambda a, b: meshes.pop(0), 10.0, 2.5)
    assert info.value.first.quality["elements"] == 100  # block 6's own sizes
    assert [a["size_factor"] for a in info.value.attempts] == list(mesh_check.REMESH_FACTORS)
    assert "-0.5" in str(info.value)


def test_a_stretched_mesh_keeps_its_sets_and_reaches_the_thickness():
    mesh = calculix.Mesh(
        nodes={1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 15.0)}, elements=[], sets={"top": [2]}, quality={}
    )
    out = mesh_check.stretch_mesh(mesh, 2.0)
    assert out.nodes[2] == (1.0, 0.0, 30.0) and out.nodes[1] == (0.0, 0.0, 0.0)
    assert out.sets == {"top": [2]} and out.quality["stretched_after_meshing"] == 2.0


class MemoryStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, uri: str) -> bytes:
        return self.files[uri]

    def write(self, run_id: str, block: str, name: str, data: bytes) -> str:
        uri = f"mem://{run_id}/{block}/{name}"
        self.files[uri] = data
        return uri


def run_block6_on_fake_meshes(monkeypatch, qualities: list[float]):
    """Block 6 on a 400 x 300 x 15 mm plate with Gmsh and CalculiX replaced by fakes: the n-th mesh
    has the n-th minimum scaled Jacobian."""
    calls: list[dict] = []

    def mesh_step(step_file, size_max, size_min, timeout, z_scale=1.0, high_order_optimize=0):
        calls.append({"size_max": size_max, "high_order_optimize": high_order_optimize})
        return calculix.Mesh(
            nodes={1: (50.0, 50.0, 0.0), 2: (200.0, 150.0, 15.0)},
            elements=[[1, 1, 2, 1, 2, 1, 2, 1, 2, 1, 2]],
            sets={"bores": [1], "top": [2]},
            quality={"elements": 1, "min_scaled_jacobian": qualities[len(calls) - 1]},
        )

    def run_ccx(deck, mesh, timeout):
        return calculix.Results(200.0, 1, (50.0, 50.0, 0.0), 0.1, 2, extra={"version": "test"})

    monkeypatch.setattr(calculix, "mesh_step", mesh_step)
    monkeypatch.setattr(calculix, "run_ccx", run_ccx)
    loc = SourceLocator(file_id="f" * 64, version="v", handle="1A", confidence=1.0)
    graph = DesignGraph(
        nodes=[
            DesignNode(id="dim.L", kind="parameter", attributes={"role": "length", "value_mm": 400.0}),
            DesignNode(id="dim.W", kind="parameter", attributes={"role": "width", "value_mm": 300.0}),
            DesignNode(id="dim.T", kind="parameter", attributes={"role": "thickness", "value_mm": 15.0}),
            DesignNode(id="hole1.diameter", kind="parameter", attributes={"value_mm": 30.0}),
            DesignNode(id="material", kind="material", attributes={"name": "S355JR"}),
        ]
    )
    store = MemoryStore()
    store.files["mem://in/graph"] = graph.model_dump_json().encode()
    store.files["mem://in/step"] = b"ISO-10303-21; fake"
    req = BlockRequest(
        run_id="r",
        inputs=[
            Artifact(kind="step", uri="mem://in/step", schema_version="0.1.0", sources=[loc]),
            Artifact(kind="design_graph", uri="mem://in/graph", schema_version="0.1.0", sources=[loc]),
        ],
        params={"domain_pack": "construction"},
    )
    result = SolverConnectors(store).run(req)
    runs = SolverRuns.model_validate_json(store.read(result.outputs[1].uri)) if result.outputs else None
    return result, runs, calls


def test_block6_remeshes_an_inverted_mesh_and_says_so(monkeypatch):
    result, runs, calls = run_block6_on_fake_meshes(monkeypatch, [-0.03, 0.4])
    factor = mesh_check.REMESH_FACTORS[1]
    assert [c["size_max"] for c in calls] == [7.5, 7.5 * factor]
    assert all(c["high_order_optimize"] == mesh_check.HIGH_ORDER_OPTIMIZE for c in calls)
    flag = next(f for f in result.flags if f.code == "MESH_QUALITY")
    assert flag.severity == "info" and "-0.03" in flag.message
    assert runs is not None and runs.mesh.size_max_mm == pytest.approx(7.5 * factor)
    assert runs.mesh.min_scaled_jacobian == 0.4
    assert any("re-meshed" in a for a in runs.runs[0].assumptions)
    check = result.metrics["mesh_check"]
    assert check["size_factor"] == factor and len(check["attempts"]) == 2


def test_block6_flags_a_mesh_it_cannot_fix_for_review(monkeypatch):
    result, runs, calls = run_block6_on_fake_meshes(monkeypatch, [-0.03, -0.02, -0.01])
    assert len(calls) == len(mesh_check.REMESH_FACTORS)
    flag = next(f for f in result.flags if f.code == "MESH_QUALITY")
    assert flag.severity == "review" and result.status == "needs_review"
    assert runs is not None and runs.mesh.size_max_mm == 7.5 and runs.mesh.min_scaled_jacobian == -0.03
    assert any("inverted elements" in a for a in runs.runs[0].assumptions)


def test_block6_valid_mesh_has_no_mesh_flag(monkeypatch):
    result, runs, calls = run_block6_on_fake_meshes(monkeypatch, [0.6])
    assert len(calls) == 1 and "MESH_QUALITY" not in {f.code for f in result.flags}
    assert runs is not None and not any("mesh check" in a for a in runs.runs[0].assumptions)


def test_solver_failure_message_keeps_the_exit_code_and_the_error_lines():
    out = "summary\n" * 50 + " *ERROR in e_c3d: nonpositive jacobian determinant in element 7\n" + "x " * 400
    msg = calculix.solver_failure(201, out)
    assert msg.startswith("CalculiX failed (exit code 201): *ERROR in e_c3d: nonpositive jacobian")


@needs_tools
def test_calculix_failure_names_the_cause():
    """One inverted element: CalculiX stops, and the message keeps its error line."""
    corners = {1: (0.0, 0.0, 0.0), 2: (0.0, 1.0, 0.0), 3: (1.0, 0.0, 0.0), 4: (0.0, 0.0, 1.0)}
    mids = {5: (1, 2), 6: (2, 3), 7: (3, 1), 8: (1, 4), 9: (2, 4), 10: (3, 4)}  # C3D10 edge order
    nodes = dict(corners)
    for n, (a, b) in mids.items():
        pa, pb = corners[a], corners[b]
        nodes[n] = ((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2, (pa[2] + pb[2]) / 2)
    mesh = calculix.Mesh(nodes=nodes, elements=[[1, *range(1, 11)]], sets={}, quality={})
    deck = calculix.write_inp(mesh, 210000.0, 0.3, [1, 2, 3], {4: (0.0, 0.0, 1.0)})
    with pytest.raises(RuntimeError) as info:
        calculix.run_ccx(deck, mesh, timeout=120)
    assert str(info.value).startswith("CalculiX failed (exit code")
    assert "jacobian" in str(info.value).lower()


@needs_tools
def test_stretched_plate_keeps_its_bore_and_top_sets(tmp_path):
    """Gmsh finds the sets before the stretch and maps them through it (a stretch makes B-splines)."""
    import cadquery as cq

    t, d = 20.0, 22.0
    plate = (
        cq.Workplane("XY")
        .box(200.0, 160.0, t, centered=False)
        .faces(">Z")
        .workplane(centerOption="CenterOfBoundBox")
        .rect(120.0, 80.0, forConstruction=True)
        .vertices()
        .hole(d)
    )
    step = tmp_path / "plate.step"
    cq.exporters.export(plate, str(step))
    centres = [(40.0, 40.0), (160.0, 40.0), (40.0, 120.0), (160.0, 120.0)]
    for z_scale in (1.0, 1.3):
        mesh = calculix.mesh_step(step, 10.0, 2.5, timeout=300, z_scale=z_scale, high_order_optimize=1)
        top, bores = mesh.sets["top"], mesh.sets["bores"]
        assert top and bores
        assert all(mesh.nodes[n][2] == pytest.approx(t * z_scale) for n in top)
        for n in bores:
            x, y, _ = mesh.nodes[n]
            assert min(math.hypot(x - cx, y - cy) for cx, cy in centres) == pytest.approx(d / 2, abs=0.05)
        zs = [mesh.nodes[n][2] for n in bores]
        assert min(zs) == pytest.approx(0.0, abs=1e-6) and max(zs) == pytest.approx(t * z_scale)
        assert mesh_check.is_valid(mesh)
