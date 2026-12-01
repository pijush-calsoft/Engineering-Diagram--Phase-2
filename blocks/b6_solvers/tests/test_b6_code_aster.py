"""Code_Aster connector (OD-74) and block 6 solver selection.

The unit tests replace Code_Aster with a fake runner and always run; the benchmark runs the real
solver and skips when Code_Aster, CalculiX or Gmsh is not installed (setup guide §3a).
"""

import json
import subprocess
from pathlib import Path

import pytest

from edp_b6_solvers import block as b6
from edp_b6_solvers import calculix, code_aster
from edp_b6_solvers.block import SolverConnectors
from edp_contracts import Artifact, BlockRequest, SourceLocator
from edp_contracts.artifacts.design_graph import DesignGraph, DesignNode
from edp_contracts.artifacts.solver_runs import SolverRuns

ASTER = code_aster.aster_prefix() is not None
MESHER = calculix.gmsh_python() is not None
needs_aster = pytest.mark.skipif(
    not (ASTER and MESHER), reason="Code_Aster or Gmsh not installed (setup guide)"
)

# One C3D10 element, CalculiX node order: corners 1-4, mid-edge nodes 5-10 on 1-2, 2-3, 3-1, 1-4, 2-4, 3-4.
TET = calculix.Mesh(
    nodes={
        1: (0.0, 0.0, 0.0),
        2: (1.0, 0.0, 0.0),
        3: (0.0, 1.0, 0.0),
        4: (0.0, 0.0, 1.0),
        5: (0.5, 0.0, 0.0),
        6: (0.5, 0.5, 0.0),
        7: (0.0, 0.5, 0.0),
        8: (0.0, 0.0, 0.5),
        9: (0.5, 0.0, 0.5),
        10: (0.0, 0.5, 0.5),
    },
    elements=[[7, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]],
    sets={},
    quality={"elements": 1},
)


def test_tetra10_is_reordered_with_each_mid_node_on_its_edge():
    mail = code_aster.write_mail(TET, {"NFIX": [1, 2, 3]})
    cell = next(ln for ln in mail.splitlines() if ln.startswith("E7 ")).split()[1:]
    conn = [int(n[1:]) for n in cell]
    assert conn[:4] == [1, 3, 2, 4]  # Code_Aster orientation: corners 2 and 3 swapped
    edges = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))  # Code_Aster TETRA10 mid-edge order
    for mid, (a, b) in zip(conn[4:], edges, strict=True):
        pa, pb, pm = TET.nodes[conn[a]], TET.nodes[conn[b]], TET.nodes[mid]
        assert pm == tuple((pa[i] + pb[i]) / 2 for i in range(3))
    assert "GROUP_NO\nNFIX\nN1 N2 N3\nFINSF" in mail and mail.rstrip().endswith("FIN")


def test_study_groups_equal_nodal_forces_and_names_the_material():
    study = code_aster.write_study(TET, 210000.0, 0.3, [1, 2, 3], {4: (0.0, 0.0, 5.0), 9: (0.0, 0.0, 5.0)})
    assert "GROUP_NO\nF0\nN4 N9\nFINSF" in study["job.mail"]
    comm = study["job.comm"]
    assert 'GROUP_NO="F0", FX=0.0, FY=0.0, FZ=5.0' in comm and "E=210000.0, NU=0.3" in comm
    assert 'MODELISATION="3D"' in comm and "MECA_STATIQUE" in comm and 'METHODE="MUMPS"' in comm
    with pytest.raises(ValueError):
        code_aster.write_study(TET, 210000.0, 0.3, [], {4: (0.0, 0.0, 5.0)})


def test_results_map_code_aster_positions_to_block6_ids_and_take_the_peak():
    """Code_Aster 18 names nodes and cells by their 1-based position in the mesh file."""
    disp, stress = code_aster.parse_results(
        {
            "node": ["1", "2"],
            "dx": [0.0, 3e-3],
            "dy": [0.0, 4e-3],
            "dz": [0.0, 0.0],
            "cell": ["1", "1", "2", "E9"],
            "vmis": [100.0, 200.0, 50.0, 10.0],
        },
        node_ids=[10, 40],
        cell_ids=[7, 8],
    )
    assert disp == {10: 0.0, 40: pytest.approx(5e-3)} and stress == {7: 200.0, 8: 50.0, 9: 10.0}


def test_failure_message_and_version():
    out = "Version 18.1.17 modifiée le 29/11/2026\n <F> <MODELISA_1> bad group\n--- DIAGNOSTIC JOB : <F>\n"
    assert code_aster.version(out) == "18.1.17"
    msg = code_aster.solver_failure(1, out)
    assert msg.startswith("Code_Aster failed (exit code 1)") and "MODELISA_1" in msg


def test_run_with_a_fake_runner(monkeypatch, tmp_path):
    """The run_aster process replaced: it gets the job files and writes the results JSON."""
    seen: dict = {}

    def fake_run(cmd, cwd, env, **kw):  # noqa: ANN001, ANN003
        seen.update(
            files=sorted(p.name for p in Path(cwd).iterdir()), export=(Path(cwd) / "job.export").read_text()
        )
        data = {"node": ["4"], "dx": [0.0], "dy": [0.0], "dz": [0.25], "cell": ["1"], "vmis": [42.0]}
        Path(env["EDP_ASTER_OUT"]).write_text(json.dumps(data), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "Version 18.1.17 modifiée le 29/11/2026\n", "")

    monkeypatch.setattr(code_aster, "aster_prefix", lambda: tmp_path)
    monkeypatch.setattr(code_aster.process, "run_tree", fake_run)
    study = code_aster.write_study(TET, 210000.0, 0.3, [1, 2, 3], {4: (0.0, 0.0, 1.0)})
    result = code_aster.run_code_aster(study, TET, timeout=60)
    assert (
        seen["files"] == ["job.comm", "job.export", "job.mail"] and "F mail job.mail D 20" in seen["export"]
    )
    assert (result.max_von_mises, result.max_element, result.max_displacement) == (42.0, 7, 0.25)
    assert result.max_point == pytest.approx((0.25, 0.25, 0.25)) and result.extra["version"] == "18.1.17"


def test_timeout_kills_the_whole_process_tree(tmp_path):
    """run_aster is a wrapper (cmd, Python) around the solver: the timeout must hold for the tree.
    The child here is a grandchild that would sleep 30 s; the call must return in a few seconds."""
    import sys
    import time

    from edp_b6_solvers import process

    grandchild = "import time; time.sleep(30)"
    wrapper = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {grandchild!r}])"
    started = time.perf_counter()
    with pytest.raises(subprocess.TimeoutExpired):
        process.run_tree([sys.executable, "-c", wrapper], cwd=tmp_path, env=None, timeout=2)
    assert time.perf_counter() - started < 15


def test_missing_code_aster_raises_solver_unavailable(monkeypatch, tmp_path):
    monkeypatch.setenv("EDP_CODE_ASTER", str(tmp_path / "nowhere"))
    assert code_aster.aster_prefix() is None
    with pytest.raises(calculix.SolverUnavailableError):
        code_aster.run_code_aster({}, TET, timeout=1)


# ---- block 6 solver selection -----------------------------------------------------------------


class MemoryStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, uri: str) -> bytes:
        return self.files[uri]

    def write(self, run_id: str, block: str, name: str, data: bytes) -> str:
        uri = f"mem://{run_id}/{block}/{name}"
        self.files[uri] = data
        return uri


def run_block6(monkeypatch, params: dict, aster=None):  # noqa: ANN001
    """Block 6 on a 400 x 300 x 15 mm plate with Gmsh and every solver replaced by fakes."""
    called: list[str] = []

    def mesh_step(step_file, size_max, size_min, timeout, z_scale=1.0, high_order_optimize=0):  # noqa: ANN001
        return calculix.Mesh(
            nodes={1: (50.0, 50.0, 0.0), 2: (200.0, 150.0, 15.0)},
            elements=[[1, 1, 2, 1, 2, 1, 2, 1, 2, 1, 2]],
            sets={"bores": [1], "top": [2]},
            quality={"elements": 1, "min_scaled_jacobian": 0.5},
        )

    def fake(name: str, stress: float):
        def run(job, mesh, timeout):  # noqa: ANN001
            called.append(name)
            return calculix.Results(stress, 1, (50.0, 50.0, 0.0), 0.1, 2, extra={"version": f"{name}-v"})

        return run

    monkeypatch.setattr(calculix, "mesh_step", mesh_step)
    monkeypatch.setattr(calculix, "run_ccx", fake("calculix", 200.0))
    monkeypatch.setattr(code_aster, "run_code_aster", aster or fake("code_aster", 210.0))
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
        params={"domain_pack": "construction", **params},
    )
    result = SolverConnectors(store).run(req)
    runs = SolverRuns.model_validate_json(store.read(result.outputs[1].uri)) if result.outputs else None
    return result, runs, called


def test_block6_default_solver_is_calculix(monkeypatch):
    result, runs, called = run_block6(monkeypatch, {})
    assert called == ["calculix"] and result.metrics["solver"] == "calculix"
    assert (
        runs is not None
        and runs.runs[0].solver == "calculix"
        and runs.runs[0].solver_run_id.startswith("ccx-")
    )


def test_block6_runs_code_aster_when_selected(monkeypatch):
    result, runs, called = run_block6(monkeypatch, {"solver": "code_aster"})
    assert called == ["code_aster"] and result.status in ("ok", "needs_review")
    run = runs.runs[0] if runs else None
    assert run is not None and (run.solver, run.solver_version) == ("code_aster", "code_aster-v")
    assert run.max_von_mises_MPa == 210.0 and run.solver_run_id.startswith("aster-")


def test_block6_unknown_solver_is_a_block_flag(monkeypatch):
    result, _, called = run_block6(monkeypatch, {"solver": "abaqus"})
    assert called == [] and result.status == "failed"
    assert [(f.code, f.severity) for f in result.flags] == [("UNKNOWN_SOLVER", "block")]


def test_block6_solver_not_installed_is_a_block_flag(monkeypatch):
    def unavailable(job, mesh, timeout):  # noqa: ANN001
        raise calculix.SolverUnavailableError("Code_Aster not found")

    result, _, _ = run_block6(monkeypatch, {"solver": "code_aster"}, aster=unavailable)
    assert result.status == "failed"
    assert [(f.code, f.severity) for f in result.flags] == [("SOLVER_UNAVAILABLE", "block")]


def test_block6_bad_fmea_sheet_fails_before_any_solver_runs(monkeypatch):
    from edp_b6_solvers import fmea

    def bad(pack: str):  # noqa: ANN202
        raise fmea.FmeaError("fmea.csv row 2: no failure mode")

    monkeypatch.setattr(fmea, "load_pack", bad)
    result, _, called = run_block6(monkeypatch, {})
    assert called == [] and result.status == "failed" and result.outputs == []
    assert [(f.code, f.severity) for f in result.flags] == [("FMEA_INVALID", "block")]


def test_block6_attaches_the_stress_margin_to_the_pack_fmea(monkeypatch):
    result, _, _ = run_block6(monkeypatch, {})
    by_id = {m["id"]: m for m in result.metrics["fmea"]}
    assert by_id["BP-FM-01"]["status"] == "checked" and by_id["BP-FM-01"]["quantity"] == "stress"
    assert by_id["BP-FM-02"]["status"] == "not_checked" and by_id["BP-FM-02"]["margins"] == []
    assert "FMEA_MODE_NOT_CHECKED" in {f.code for f in result.flags}


def test_solver_table_entries_resolve():
    for name, conn in b6.SOLVERS.items():
        module = __import__(f"edp_b6_solvers.{conn.module}", fromlist=[conn.run])
        assert callable(getattr(module, conn.write)) and callable(getattr(module, conn.run)), name


# ---- benchmark (AC-P5-01, plan §10 risk 3: benchmark gate per connector) ----------------------


@needs_aster
def test_code_aster_cantilever_benchmark_within_three_percent(tmp_path):
    """The CalculiX connector's benchmark (test_b6_solvers.py), solved by Code_Aster.

    A 200 x 20 x 20 mm steel cantilever, fixed at x = 0, 1 kN down at the free end. Reference tip
    deflection from Timoshenko beam theory: F L^3 / (3 E I) + F L / (k G A), k = 5/6.
    """
    import cadquery as cq

    L, b, E, nu, F = 200.0, 20.0, 210000.0, 0.3, 1000.0
    step = tmp_path / "bar.step"
    cq.exporters.export(cq.Workplane("XY").box(L, b, b, centered=False), str(step))
    mesh = calculix.mesh_step(step, 4.0, 2.0, timeout=300)
    fixed = [n for n, p in mesh.nodes.items() if abs(p[0]) < 1e-6]
    tip = [n for n, p in mesh.nodes.items() if abs(p[0] - L) < 1e-6]
    loads = {n: (0.0, 0.0, -F / len(tip)) for n in tip}
    result = b6.solve("code_aster", mesh, E, nu, fixed, loads, timeout=600)
    inertia, area, shear = b**4 / 12, b * b, E / (2 * (1 + nu))
    reference = F * L**3 / (3 * E * inertia) + F * L / (5 / 6 * shear * area)
    assert result.max_displacement == pytest.approx(reference, rel=0.03)
    # Ids map back to block 6's mesh: largest deflection at the free end, peak stress at the clamped end.
    assert mesh.nodes[result.max_displacement_node][0] == pytest.approx(L)
    assert result.max_point[0] < 0.1 * L and result.extra["version"]
