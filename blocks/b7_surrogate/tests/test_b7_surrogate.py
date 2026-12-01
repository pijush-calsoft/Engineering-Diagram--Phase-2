"""Block 7: DoE, Gaussian-process surrogate, envelope, flags, MLflow registry and pass-through.

Most tests inject a fake solver (a plate-bending power law, stress proportional to load / t^2), so
they need neither CalculiX nor Gmsh. One test runs the real connector on a small plate and is skipped
where the tools are missing (setup guide §3a)."""

import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import numpy as np
import pytest

from edp_b6_solvers import calculix, mesh_check, packs
from edp_b7_surrogate import Surrogate
from edp_b7_surrogate import solve as solve_mod
from edp_b7_surrogate import surrogate as sg
from edp_b7_surrogate.settings import Settings
from edp_b7_surrogate.solve import (
    CaseResult,
    NotPrismaticError,
    PointResult,
    SolveContext,
    calculix_solver,
    recover_sets,
)
from edp_contracts import Artifact, BlockRequest, SourceLocator
from edp_contracts.artifacts.design_graph import DesignGraph, DesignNode
from edp_contracts.artifacts.envelope import Envelopes
from edp_contracts.artifacts.solver_runs import MaterialUsed, MeshInfo, SolverRun, SolverRuns

TOOLS = calculix.ccx_path() is not None and calculix.gmsh_python() is not None
LC = "BP-UPLIFT-ILLUSTRATIVE"
DRAWING = SourceLocator(file_id="f" * 64, version="v1", handle="9E", confidence=1.0)
A_PER_KN = 986.0 * 15.0**2 / 100.0  # stress per kN times t^2: 986 MPa at 15 mm under 100 kN


class MemoryStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, uri: str) -> bytes:
        return self.files[uri]

    def write(self, run_id: str, block: str, name: str, data: bytes) -> str:
        uri = f"mem://{run_id}/{block}/{name}"
        self.files[uri] = data
        return uri


def power_law(ctx: SolveContext, scale=lambda t, n: 1.0):
    """Fake solver: stress = A * load / t^2 (times ``scale(t, call number)``)."""
    calls: list[float] = []

    def solve(t: float) -> PointResult:
        calls.append(t)
        cases = {
            lc["id"]: CaseResult(
                load_case_id=lc["id"],
                solver_run_id=f"fake-{uuid.uuid4().hex[:8]}",
                max_von_mises_MPa=A_PER_KN * float(lc["axial_tension_kN"]) / t**2 * scale(t, len(calls)),
                max_displacement_mm=1.0,
            )
            for lc in ctx.load_cases
        }
        z = t / ctx.nominal_thickness
        return PointResult(t, z, ctx.model_version(z), 0.01, cases, mesh_elements=100)

    solve.calls = calls  # type: ignore[attr-defined]
    return solve


def inputs(store: MemoryStore, thickness: float = 15.0, grade: str = "S355JR") -> list[Artifact]:
    graph = DesignGraph(
        nodes=[
            DesignNode(id="dim.L", kind="parameter", attributes={"role": "length", "value_mm": 580.0}),
            DesignNode(id="dim.W", kind="parameter", attributes={"role": "width", "value_mm": 290.0}),
            DesignNode(
                id="dim.T",
                kind="parameter",
                attributes={"role": "thickness", "value_mm": thickness},
                sources=[DRAWING],
            ),
            DesignNode(id="hole1.diameter", kind="parameter", attributes={"value_mm": 30.0}),
            DesignNode(id="material", kind="material", attributes={"name": grade}),
        ]
    )
    row = SourceLocator(file_id="c" * 64, version="construction/load_cases.json@c", handle=LC, confidence=1.0)
    runs = SolverRuns(
        domain_pack="construction",
        materials_sha256="m",
        load_cases_sha256="c",
        mesh=MeshInfo(elements=1, nodes=1, element_type="C3D10", size_max_mm=7.5, size_min_mm=1.875),
        runs=[
            SolverRun(
                solver_run_id="ccx-block6",
                solver="calculix",
                load_case_id=LC,
                load_case_row=row,
                illustrative_load=True,
                model_version="mem://step#sha256=x",
                material=MaterialUsed(grade=grade, fy_MPa=355, gamma_M0=1.0, E_MPa=210000, nu=0.3, row=row),
                total_force_N=100000.0,
                fixed_nodes=1,
                loaded_nodes=1,
                max_von_mises_MPa=A_PER_KN * 100 / thickness**2,
                max_point_mm=(0, 0, 0),
                max_displacement_mm=1.0,
                allowable_MPa=355.0,
                seconds=1.0,
            )
        ],
    )
    store.files["mem://in/graph"] = graph.model_dump_json().encode()
    store.files["mem://in/runs"] = runs.model_dump_json().encode()
    store.files["mem://in/step"] = b"ISO-10303-21; fake"
    store.files["mem://in/margins"] = b'{"margins": []}'
    return [
        Artifact(kind="design_graph", uri="mem://in/graph", schema_version="0.1.0", sources=[DRAWING]),
        Artifact(kind="solver_runs", uri="mem://in/runs", schema_version="0.1.0", sources=[DRAWING]),
        Artifact(kind="step", uri="mem://in/step", schema_version="0.1.0", sources=[DRAWING]),
        Artifact(kind="margins", uri="mem://in/margins", schema_version="0.1.0", sources=[DRAWING]),
    ]


def run_block(tmp_path, factory=power_law, params=None, thickness=15.0, registry_dir=None):
    store = MemoryStore()
    block = Surrogate(store, solver_factory=factory, registry_dir=registry_dir or tmp_path / "mlflow")
    req = BlockRequest(
        run_id="run-1",
        inputs=inputs(store, thickness),
        params={"domain_pack": "construction"} if params is None else params,
    )
    result = block.run(req)
    env = None
    if result.outputs and result.outputs[0].uri.startswith("mem://"):
        env = Envelopes.model_validate_json(store.read(result.outputs[0].uri)).envelopes[0]
    return result, env


def pack_copy(tmp_path, monkeypatch, **changes) -> Path:
    """A copy of the construction pack under EDP_DOMAIN_PACKS, with doe.json edited (None removes it)."""
    root = tmp_path / "packs"
    shutil.copytree(packs.REPO_PACKS / "construction", root / "construction")
    doe = root / "construction" / "doe.json"
    data = json.loads(doe.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if value is None:
            doe.unlink()
            break
        section, field = key.split("__")
        data[section][field] = value
    else:
        doe.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("EDP_DOMAIN_PACKS", str(root))
    return root


# ---------------------------------------------------------------- surrogate maths


def test_design_is_reproducible_and_keeps_the_range_ends_for_training():
    train, hold = sg.design(12.0, 30.0, 6, 3, 2026)
    assert (train, hold) == sg.design(12.0, 30.0, 6, 3, 2026)
    assert len(train) == 6 and len(hold) == 3
    assert all(12.0 <= t <= 30.0 for t in train + hold)
    assert min(train) < min(hold) and max(hold) < max(train)


def test_gp_on_a_power_law_meets_the_holdout_target_and_covers_the_holdout_points():
    train, hold = sg.design(12.0, 30.0, 6, 3, 2026)
    model = sg.Surrogate(2026).fit(train, [A_PER_KN / t**2 for t in train])
    solved = [A_PER_KN * 100 / t**2 for t in hold]
    assert sg.holdout_error(model, hold, solved, 100.0) < 0.01
    assert all(sg.inside_interval(model, hold, solved, 100.0))
    p = model.predict([20.0], 100.0)
    assert p.low[0] < p.stress[0] < p.high[0]


def test_interval_includes_the_leave_one_out_scatter():
    train = [12.0, 14.5, 17.0, 20.0, 24.0, 29.0]
    exact = sg.Surrogate(2026).fit(train, [A_PER_KN / t**2 for t in train])
    noisy = sg.Surrogate(2026).fit(
        train, [A_PER_KN / t**2 * (1 + 0.04 * (-1) ** i) for i, t in enumerate(train)]
    )
    assert exact.loo_rmse < 1e-3 < 0.01 < noisy.loo_rmse
    p = noisy.predict([18.5], 1.0)
    assert p.high[0] / p.stress[0] - 1 > 1.6 * noisy.loo_rmse * 0.9  # at least the scatter term (z = 1.645)


def test_boundary_and_its_band_come_from_the_margin_curves():
    ts = np.linspace(10.0, 30.0, 201)
    curve = sg.Curve(ts, ts / 20.0, ts / 22.0, ts / 18.0, ts, ts, ts)
    b = sg.find_boundary(curve)
    assert b.value == pytest.approx(20.0) and b.value_low == pytest.approx(18.0)
    assert b.value_high == pytest.approx(22.0) and b.note == ""
    above = sg.find_boundary(sg.Curve(ts, ts / 5, ts / 6, ts / 4, ts, ts, ts))
    assert above.value is None and "above" in above.note


def test_a_lone_band_edge_crossing_keeps_its_own_side():
    """Review 2026-11-27: a lone pessimistic crossing (thicker than the boundary) went into value_low."""
    ts = np.linspace(12.0, 30.0, 1001)
    margin = ts / 20.0
    # Optimistic edge 1.8 * t / 20 stays above 1 on 12..30 mm: only the pessimistic edge crosses (25 mm).
    pessimistic_only = sg.find_boundary(sg.Curve(ts, margin, margin * 0.8, margin * 1.8, ts, ts, ts))
    assert pessimistic_only.value == pytest.approx(20.0) and pessimistic_only.value_low is None
    assert pessimistic_only.value_high == pytest.approx(25.0)
    assert "a band edge does not cross" in pessimistic_only.note
    # Pessimistic edge 0.5 * t / 20 stays below 1: only the optimistic edge crosses (20 / 1.2 mm).
    optimistic_only = sg.find_boundary(sg.Curve(ts, margin, margin * 0.5, margin * 1.2, ts, ts, ts))
    assert optimistic_only.value_low == pytest.approx(20.0 / 1.2) and optimistic_only.value_high is None
    for b in (pessimistic_only, optimistic_only):
        assert b.value is not None
        assert b.value_low is None or b.value_low <= b.value
        assert b.value_high is None or b.value_high >= b.value


def test_crossing_at_a_step_in_the_allowable_is_found():
    ts = np.array([15.0, 16.0, 16.5, 17.0])
    assert sg.crossings(ts, np.array([0.9, 1.1, 0.95, 1.05])) == pytest.approx(
        [15.5, 16.0 + 0.5 * 0.1 / 0.15, 16.75]
    )


def test_settings_reject_values_that_cannot_work(tmp_path, monkeypatch):
    pack_copy(tmp_path, monkeypatch, design_variable__low_factor=1.2)
    with pytest.raises(packs.PackError):
        Settings.from_pack(packs.load("construction", "doe.json"))


# ---------------------------------------------------------------- block with a fake solver


def test_block_writes_an_envelope_with_locators_boundary_and_spot_checks(tmp_path):
    result, env = run_block(tmp_path)
    assert result.status == "ok", result.flags
    codes = {f.code: f.severity for f in result.flags}
    assert codes["ILLUSTRATIVE_LOAD"] == "info" and codes["INTERVAL_COVERAGE_SMALL_SAMPLE"] == "info"
    assert "ENVELOPE_RANGE_CLIPPED" not in codes  # 2 x 15 mm = 30 mm is inside the 40 mm band

    assert env is not None and env.load_case_id == LC
    assert env.load_case_row.handle == LC and env.load_case_row.version.startswith(
        "construction/load_cases.json@"
    )
    var = env.variables[0]
    assert (var.low, var.high, var.nominal) == pytest.approx((12.0, 30.0, 15.0))
    assert var.source == DRAWING  # the drawing's thickness dimension
    roles = [p.role for p in env.points]
    assert roles.count("train") == 6 and roles.count("holdout") == 3 and roles.count("spot_check") >= 1
    for p in env.points:
        assert p.solver_run_id.startswith("fake-") and "#z_scale=" in p.model_version
        assert p.model_version.startswith("mem://in/step#sha256=")
    # Analytic crossing: 345 MPa (16 < t <= 40) = A * 100 / t^2.
    exact = (A_PER_KN * 100 / 345.0) ** 0.5
    b = env.boundaries[0]
    assert b.threshold == 1.0 and b.value == pytest.approx(exact, rel=0.01)
    assert b.value_low is not None and b.value_high is not None and b.value_low <= b.value <= b.value_high
    spot = [p for p in env.points if p.role == "spot_check"]
    assert any(p.inputs["thickness"] == pytest.approx(b.value) for p in spot)
    assert all(p.outputs["predicted_low_MPa"] <= p.outputs["max_von_mises_MPa"] for p in spot)

    s = env.surrogate
    assert s is not None and s.holdout_error is not None and s.holdout_error < sg.HOLDOUT_TARGET
    assert s.interval_level == 0.9 and s.interval_coverage == 1.0
    assert s.training_data_version.startswith("sha256:") and "maximum" in s.holdout_error_definition
    assert s.registry_uri == f"models:/edp-b7-construction-{LC}/1"
    # Margin follows the yield band: 355 MPa up to 16 mm, 345 MPa above (EN 10025-2).
    at_15 = min(env.curve, key=lambda c: abs(c.inputs["thickness"] - 15.0))
    t15 = at_15.inputs["thickness"]
    assert at_15.predicted_margin == pytest.approx(355.0 / (A_PER_KN * 100 / t15**2), rel=0.01)
    assert at_15.margin_low <= at_15.predicted_margin <= at_15.margin_high
    assert at_15.capacity["axial_tension_kN"] == pytest.approx(100.0 * at_15.predicted_margin)
    assert len(env.curve) == 31
    sens = env.sensitivity
    assert sens is not None and set(sens.first_order) == {"thickness", "axial_tension_kN"}
    assert sens.samples == 1024 * 4 and sens.total_order["thickness"] > 0

    m = result.metrics
    assert m["points"] == {"train": 6, "holdout": 3, "spot_check": len(spot), "failed": 0}
    check = m["load_cases"][0]["block6_check"]
    assert check["solver_run_id"] == "ccx-block6"
    assert check["surrogate_margin"] == pytest.approx(check["block6_margin"], rel=0.01)
    assert len(m["solves"]) == 9 + len(spot) and m["total_seconds"] >= 0


def test_override_thickness_sets_the_range_and_is_stated(tmp_path):
    result, env = run_block(
        tmp_path, params={"domain_pack": "construction", "overrides": {"thickness": 30.0}}
    )
    assert env is not None
    assert (env.variables[0].nominal, env.variables[0].high) == (30.0, 40.0)  # 60 mm clipped to the band
    assert "ENVELOPE_RANGE_CLIPPED" in {f.code for f in result.flags}
    assert any("override" in a for a in env.assumptions)


def test_noisy_solver_flags_the_holdout_error_for_review(tmp_path):
    result, env = run_block(
        tmp_path, factory=lambda ctx: power_law(ctx, lambda t, n: 1.25 if int(t * 1000) % 2 else 0.8)
    )
    assert env is not None and env.surrogate is not None and env.surrogate.holdout_error > 0.05
    assert result.status == "needs_review"
    assert "SURROGATE_ERROR_ABOVE_TARGET" in {f.code for f in result.flags if f.severity == "review"}


def test_spot_check_outside_the_band_is_flagged(tmp_path):
    # The DoE batch (9 solves) follows the power law; the spot checks come out 40 % higher.
    result, env = run_block(tmp_path, factory=lambda ctx: power_law(ctx, lambda t, n: 1.4 if n > 9 else 1.0))
    flags = [f for f in result.flags if f.code == "ENVELOPE_SPOT_CHECK_OUTSIDE_BAND"]
    assert flags and flags[0].severity == "review" and result.status == "needs_review"
    assert env is not None and env.surrogate is not None and env.surrogate.interval_coverage < 1.0


def test_boundary_outside_the_range_is_reported_with_a_note(tmp_path):
    # A plate four times stiffer: margin above one over the whole range.
    result, env = run_block(tmp_path, factory=lambda ctx: power_law(ctx, lambda t, n: 0.1))
    assert env is not None and env.boundaries[0].value is None and "above" in env.boundaries[0].note
    assert "BOUNDARY_NOT_IN_RANGE" in {f.code for f in result.flags}
    spot = [p for p in env.points if p.role == "spot_check"]
    assert [p.inputs["thickness"] for p in spot] == [pytest.approx(12.0)]  # range end nearest margin 1


def flaky(failures: int):
    """A factory whose solver fails ``failures`` times for one DoE point (never the thinnest)."""
    state: dict = {"t": None, "left": failures}
    lock = threading.Lock()

    def factory(ctx):
        inner = power_law(ctx)

        def solve(t):
            with lock:
                if state["t"] is None and t > 13.0:
                    state["t"] = t
                fail = t == state["t"] and state["left"] > 0
                if fail:
                    state["left"] -= 1
            if fail:
                raise RuntimeError("CalculiX failed: test")
            return inner(t)

        return solve

    return factory, state


def test_a_point_that_fails_twice_is_flagged_and_the_rest_used(tmp_path):
    factory, _ = flaky(2)
    result, env = run_block(tmp_path, factory=factory)
    assert env is not None and "DOE_POINT_FAILED" in {f.code for f in result.flags}
    assert result.metrics["points"]["failed"] == 1 and result.status == "needs_review"
    assert any(s.get("retried") and "error" in s for s in result.metrics["solves"])


def test_a_point_that_fails_once_is_solved_on_the_retry(tmp_path):
    factory, state = flaky(1)
    result, env = run_block(tmp_path, factory=factory)
    assert env is not None and "DOE_POINT_FAILED" not in {f.code for f in result.flags}
    assert result.metrics["points"]["failed"] == 0
    assert [s["thickness_mm"] for s in result.metrics["solves"] if s.get("retried")] == [round(state["t"], 4)]


def test_registry_failure_keeps_the_envelope(tmp_path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    result, env = run_block(tmp_path, registry_dir=blocker / "mlflow")
    assert env is not None and env.surrogate is not None and env.surrogate.registry_uri is None
    flag = next(f for f in result.flags if f.code == "REGISTRY_UNAVAILABLE")
    assert flag.severity == "info" and result.status == "ok"


def test_registered_model_has_params_metrics_and_training_version(tmp_path):
    result, env = run_block(tmp_path)
    from mlflow.tracking import MlflowClient

    m = result.metrics["load_cases"][0]
    client = MlflowClient(tracking_uri=m["tracking_uri"])
    run = client.get_run(m["mlflow_run_id"])
    assert env is not None and env.surrogate is not None
    assert run.data.tags["training_data_version"] == env.surrogate.training_data_version
    assert run.data.params["load_case_id"] == LC and "holdout_error" in run.data.metrics
    assert m["tracking_uri"].startswith("file:")  # local folder store, never a network URI


def test_registered_surrogate_reproduces_the_envelope_stresses(tmp_path):
    """Review 2026-11-27: only the bare GP was registered, without its input transform or LOO widening."""
    import pickle

    from mlflow.tracking import MlflowClient

    result, env = run_block(tmp_path)
    m = result.metrics["load_cases"][0]
    client = MlflowClient(tracking_uri=m["tracking_uri"])
    path = client.download_artifacts(m["mlflow_run_id"], "model/surrogate.pkl", str(tmp_path))
    model = pickle.loads(Path(path).read_bytes())  # noqa: S301  (written by this test's own block run)
    assert isinstance(model, sg.Surrogate)
    load = 100.0
    ts = np.array([12.0, 15.0, 22.5])
    p = model.predict(ts, load)
    assert p.stress == pytest.approx(A_PER_KN * load / ts**2, rel=0.02)  # the fake solver's power law
    assert np.all(p.low < p.stress) and np.all(p.stress < p.high)
    # The params alone rebuild the median from the bare GP, for a reader without this package.
    params = client.get_run(m["mlflow_run_id"]).data.params
    x = (np.log(ts) - float(params["input_centre"])) / float(params["input_spread"])
    assert np.exp(model.gp.predict(x[:, None])) * load == pytest.approx(p.stress)
    assert float(params["loo_rmse"]) == pytest.approx(model.loo_rmse)


def test_not_prismatic_geometry_passes_through(tmp_path):
    def factory(ctx):
        def solve(t):
            raise NotPrismaticError("mesh z-extent is not the plate thickness")

        return solve

    result, env = run_block(tmp_path, factory=factory)
    assert result.status == "ok" and env is None
    assert result.outputs[0].uri.startswith("skipped://")
    assert {f.code: f.severity for f in result.flags}["GEOMETRY_NOT_PRISMATIC"] == "info"


def test_block7_uses_block6_mesh_check():
    # One copy of the inverted-element handling, in block 6 (mesh_check); block 7 imports it.
    assert solve_mod.InvalidMeshError is mesh_check.InvalidMeshError
    assert solve_mod.stretch_mesh is mesh_check.stretch_mesh
    assert not hasattr(solve_mod, "REMESH_FACTORS") and not hasattr(solve_mod, "mesh_checked")


def plate_mesh(thickness: float, quality: float = 0.6) -> calculix.Mesh:
    """A three-node stand-in for a plate mesh: a bore running bottom to top, and a top node."""
    return calculix.Mesh(
        nodes={1: (50.0, 50.0, 0.0), 2: (290.0, 145.0, thickness), 3: (50.0, 50.0, thickness)},
        elements=[[1, 1, 2, 3, 1, 2, 3, 1, 2, 3, 1]],
        sets={"bores": [1, 3], "top": [2, 3]},
        quality={"elements": 1, "min_scaled_jacobian": quality},
    )


def fake_tools(monkeypatch, qualities=(0.6,)):
    """Gmsh and CalculiX replaced: records every mesh call; the stress is 1000 / z extent."""
    calls: list[dict] = []
    lock = threading.Lock()

    def mesh_step(step_file, size_max, size_min, timeout, z_scale=1.0, high_order_optimize=0):
        with lock:
            calls.append({"size_max": size_max, "z_scale": z_scale, "hoo": high_order_optimize})
            q = qualities[min(len(calls), len(qualities)) - 1]
        return plate_mesh(15.0 * z_scale, q)

    def run_ccx(deck, mesh, timeout):
        zmax = max(p[2] for p in mesh.nodes.values())
        return calculix.Results(1000.0 / zmax, 1, (0.0, 0.0, 0.0), 0.1, 1, extra={"version": "test"})

    monkeypatch.setattr(calculix, "mesh_step", mesh_step)
    monkeypatch.setattr(calculix, "run_ccx", run_ccx)
    return calls


def solve_context(tmp_path, method: str) -> SolveContext:
    lc = packs.load("construction", "load_cases.json").data["load_cases"][0]
    return SolveContext(
        step_file=tmp_path / "x.step",
        step_uri="mem://step",
        step_sha256="0" * 64,
        nominal_thickness=15.0,
        outline={"length": 580.0, "width": 290.0, "thickness": 15.0},
        holes=[30.0],
        load_cases=[lc],
        youngs_modulus=lambda t: (210000.0, 0.3),
        timeout=60.0,
        mesh_method=method,
    )


def test_one_mesh_method_meshes_once_at_the_run_thickness_and_stretches(tmp_path, monkeypatch):
    calls = fake_tools(monkeypatch)
    solve = calculix_solver(solve_context(tmp_path, "one_mesh"))
    results = [solve(t) for t in (12.0, 15.0, 22.5)]
    # One mesh, unstretched, with block 6's sizes for 15 mm and block 6's high-order optimiser.
    assert calls == [{"size_max": 7.5, "z_scale": 1.0, "hoo": mesh_check.HIGH_ORDER_OPTIMIZE}]
    assert [r.mesh_method for r in results] == ["stretched_mesh"] * 3
    stresses = [next(iter(r.cases.values())).max_von_mises_MPa for r in results]
    assert stresses == pytest.approx([1000 / 12.0, 1000 / 15.0, 1000 / 22.5])
    assert not any(r.sets_recovered for r in results)


def test_per_thickness_method_meshes_each_point_with_its_own_sizes(tmp_path, monkeypatch):
    calls = fake_tools(monkeypatch)
    solve = calculix_solver(solve_context(tmp_path, "per_thickness"))
    for t in (12.0, 24.0):
        assert solve(t).mesh_method == "stretched_solid"
    assert [(c["size_max"], c["z_scale"]) for c in calls] == [(6.0, 0.8), (12.0, 1.6)]


def test_per_thickness_falls_back_to_a_stretched_mesh_when_every_remesh_inverts(tmp_path, monkeypatch):
    bad = (-0.1,) * len(mesh_check.REMESH_FACTORS)
    calls = fake_tools(monkeypatch, (*bad, 0.6))
    r = calculix_solver(solve_context(tmp_path, "per_thickness"))(18.0)
    assert r.mesh_method == "stretched_mesh" and r.mesh_size_factor == 1.0
    assert [c["z_scale"] for c in calls] == [1.2] * len(bad) + [1.0]


def test_unknown_mesh_method_is_refused(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        calculix_solver(solve_context(tmp_path, "nonsense"))
    pack_copy(tmp_path, monkeypatch, solver__mesh_method="nonsense")
    with pytest.raises(packs.PackError):
        Settings.from_pack(packs.load("construction", "doe.json"))


def inverted_mesh_error() -> mesh_check.InvalidMeshError:
    return mesh_check.InvalidMeshError(plate_mesh(15.0), [{"min_scaled_jacobian": -0.1, "size_factor": 1.0}])


def test_one_mesh_retries_a_transient_mesh_failure_and_keeps_a_permanent_one(tmp_path, monkeypatch):
    """Review 2026-11-27: the first failure of the shared mesh was kept for every point and every retry."""
    from edp_b7_surrogate import block as b7_block

    fake_tools(monkeypatch)
    tries: list[str] = []

    def timing_out_once(mesher, size_max, size_min):
        tries.append("mesh")
        if len(tries) == 1:
            raise TimeoutError("gmsh timed out")
        return plate_mesh(15.0), 1.0

    monkeypatch.setattr(mesh_check, "mesh_checked", timing_out_once)
    out, retried = b7_block._solve_all(calculix_solver(solve_context(tmp_path, "one_mesh")), [12.0, 18.0], 1)
    assert all(isinstance(r, PointResult) for r in out.values()), out
    assert tries == ["mesh", "mesh"] and retried == {12.0}  # meshed again once, then shared

    # A failure meshing again cannot change is kept at once: one try, every point reports it.
    tries.clear()

    def inverted(mesher, size_max, size_min):
        tries.append("mesh")
        raise inverted_mesh_error()

    monkeypatch.setattr(mesh_check, "mesh_checked", inverted)
    out, _ = b7_block._solve_all(calculix_solver(solve_context(tmp_path, "one_mesh")), [12.0, 15.0, 18.0], 2)
    assert tries == ["mesh"] and all(isinstance(r, mesh_check.InvalidMeshError) for r in out.values())

    # A transient failure is kept after ONE_MESH_ATTEMPTS tries, not retried for every point.
    tries.clear()

    def always_times_out(mesher, size_max, size_min):
        tries.append("mesh")
        raise TimeoutError("gmsh timed out")

    monkeypatch.setattr(mesh_check, "mesh_checked", always_times_out)
    out, _ = b7_block._solve_all(calculix_solver(solve_context(tmp_path, "one_mesh")), [12.0, 15.0, 18.0], 2)
    assert len(tries) == solve_mod.ONE_MESH_ATTEMPTS and all(
        isinstance(r, TimeoutError) for r in out.values()
    )


def test_a_surrogate_failure_names_the_cause_and_keeps_the_point_flags(tmp_path):
    def factory(ctx):
        def solve(t):
            raise inverted_mesh_error()

        return solve

    result, _ = run_block(tmp_path, factory=factory)
    assert result.status == "failed" and result.flags[-1].code == "SURROGATE_FAILED"
    assert (
        "InvalidMeshError: inverted elements (min scaled Jacobian down to -0.1)" in result.flags[-1].message
    )
    assert "DOE_POINT_FAILED" in {f.code for f in result.flags[:-1]}


def test_mesh_method_is_stated_in_metrics_and_assumptions(tmp_path, monkeypatch):
    # The shipped default (per_thickness), then one_mesh through an edited copy of the pack.
    result, env = run_block(tmp_path)
    assert env is not None
    assert Settings.from_pack(packs.load("construction", "doe.json")).mesh_method == "per_thickness"
    assert result.metrics["mesh_method"] == "per_thickness"
    assert any("meshed with block 6's element-size rule for that thickness" in a for a in env.assumptions)
    assert not any("one mesh topology" in a for a in env.assumptions)

    pack_copy(tmp_path, monkeypatch, solver__mesh_method="one_mesh")
    result, env = run_block(tmp_path / "one")
    assert env is not None and result.metrics["mesh_method"] == "one_mesh"
    assert any("one mesh topology" in a for a in env.assumptions)
    assert not any("for that thickness (OD-57), so mesh" in a for a in env.assumptions)


def test_missing_solver_fails_like_block_6(tmp_path):
    def factory(ctx):
        def solve(t):
            raise calculix.SolverUnavailableError("CalculiX not found")

        return solve

    result, _ = run_block(tmp_path, factory=factory)
    assert result.status == "failed" and result.flags[0].code == "SOLVER_UNAVAILABLE"


def test_runs_without_a_pack_or_after_a_skipped_block_pass_through(tmp_path):
    result, env = run_block(tmp_path, params={})
    assert (
        env is None and result.outputs[0].uri.startswith("skipped://") and result.flags[0].code == "SKIPPED"
    )
    store = MemoryStore()
    skipped = Artifact(
        kind="solver_runs", uri="skipped://run-1/b6_solvers/solver_runs", schema_version="skipped"
    )
    req = BlockRequest(
        run_id="run-1", inputs=[*inputs(store)[:1], skipped], params={"domain_pack": "construction"}
    )
    assert Surrogate(store, solver_factory=power_law).run(req).outputs[0].uri.startswith("skipped://")


def test_a_pack_without_doe_settings_passes_through(tmp_path, monkeypatch):
    pack_copy(tmp_path, monkeypatch, doe=None)
    result, env = run_block(tmp_path)
    assert env is None and "NO_DOE_SETTINGS" in {f.code for f in result.flags}


def test_doe_settings_are_labelled_as_starting_values():
    doe = packs.load("construction", "doe.json").data
    assert doe["status"].startswith("STARTING VALUES, not plan values") and "OD-65" in doe["status"]


def test_mlflow_telemetry_is_off_once_the_block_is_imported():
    # In a clean process (no pytest or CI variables, which MLflow also treats as "do not send"), with
    # the telemetry switches set the other way: importing block 7 must turn telemetry off before MLflow
    # loads. MLflow is never imported in a process without the switches set.
    env = {k: v for k, v in os.environ.items() if k not in {"PYTEST_CURRENT_TEST", "CI", "GITHUB_ACTIONS"}}
    env |= {"MLFLOW_DISABLE_TELEMETRY": "false", "DO_NOT_TRACK": "false"}
    code = (
        "import edp_b7_surrogate, os\n"
        "from mlflow.telemetry.utils import is_telemetry_disabled\n"
        "from mlflow.telemetry.client import get_telemetry_client\n"
        "print(is_telemetry_disabled(), get_telemetry_client() is None,"
        " os.environ['MLFLOW_DISABLE_TELEMETRY'])\n"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split()[-3:] == ["True", "True", "true"]


# ---------------------------------------------------------------- CalculiX


@pytest.mark.skipif(not TOOLS, reason="CalculiX or Gmsh not installed (setup guide)")
def test_calculix_envelope_on_a_small_plate(tmp_path):
    """Real connector: a 250 x 250 x 25 mm plate with four 22 mm bores, stretched along z."""
    import cadquery as cq

    t0 = 25.0
    plate = (
        cq.Workplane("XY")
        .box(250.0, 250.0, t0, centered=False)
        .faces(">Z")
        .workplane(centerOption="CenterOfBoundBox")
        .rect(150.0, 150.0, forConstruction=True)
        .vertices()
        .hole(22.0)
    )
    step = tmp_path / "plate.step"
    cq.exporters.export(plate, str(step))
    # Block 6's mesher finds the bores and the top face by surface type; on the unstretched solid the
    # sets recovered from the mesh geometry must be the same node sets.
    mesh = calculix.mesh_step(step, 11.0, 2.75, timeout=300)
    assert recover_sets(mesh) == {k: sorted(mesh.sets[k]) for k in ("top", "bores")}
    store = MemoryStore()
    arts = inputs(store, thickness=t0, grade="S355J2")
    graph = DesignGraph.model_validate_json(store.files["mem://in/graph"])
    for n in graph.nodes:
        if n.attributes.get("role") in ("length", "width"):
            n.attributes["value_mm"] = 250.0
        if n.id == "hole1.diameter":
            n.attributes["value_mm"] = 22.0
    store.files["mem://in/graph"] = graph.model_dump_json().encode()
    store.files["mem://in/step"] = step.read_bytes()
    result = Surrogate(store, registry_dir=tmp_path / "mlflow").run(
        BlockRequest(run_id="run-ccx", inputs=arts, params={"domain_pack": "construction"})
    )
    assert result.outputs and result.outputs[0].uri.startswith("mem://"), result.flags
    env = Envelopes.model_validate_json(store.read(result.outputs[0].uri)).envelopes[0]
    # Block 6's mesher finds the sets before it stretches the solid, so none are recovered from the mesh.
    assert result.metrics["node_sets_recovered"] is False
    assert not any(s.get("sets_recovered") for s in result.metrics["solves"])
    stresses = {round(p.inputs["thickness"], 3): p.outputs["max_von_mises_MPa"] for p in env.points}
    ts = sorted(stresses)
    assert stresses[ts[0]] > 1.5 * stresses[ts[-1]] > 0  # 20 mm against 40 mm: the thicker plate is stiffer
    assert env.surrogate is not None and env.surrogate.holdout_error is not None
    assert all(p.solver_run_id.startswith("ccx-") for p in env.points)
    assert {s["role"] for s in result.metrics["solves"]} >= {"train", "holdout", "spot_check"}
