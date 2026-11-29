import math

import numpy as np
import pytest

from edp_b6_solvers import calculix, convergence, mesh_check
from edp_contracts import SourceLocator
from edp_contracts.artifacts.design_graph import DesignEdge, DesignGraph, DesignNode

TOOLS = calculix.ccx_path() is not None and calculix.gmsh_python() is not None
needs_tools = pytest.mark.skipif(not TOOLS, reason="CalculiX or Gmsh not installed (setup guide)")


def smooth(h: float, exact: float = 100.0, c: float = 4.0, p: float = 2.0) -> float:
    return exact + c * h**p


# ---- maths on synthetic numbers ------------------------------------------------------------


def test_representative_size_is_the_cube_root_of_volume_per_element():
    assert convergence.representative_size(8000.0, 1) == pytest.approx(20.0)
    assert convergence.representative_size(1000.0, 8) == pytest.approx(5.0)
    with pytest.raises(ValueError):
        convergence.representative_size(1000.0, 0)


def test_relative_changes_between_levels():
    assert convergence.relative_changes([100.0, 110.0, 99.0]) == pytest.approx([0.1, -0.1])
    assert convergence.relative_changes([0.0, 1.0]) == [None]


def test_richardson_recovers_order_and_exact_value_with_constant_ratio():
    h = (1.0, 2.0, 4.0)  # finest first
    phi = tuple(smooth(x) for x in h)
    r = convergence.richardson(phi, h)
    assert r["convergence"] == "monotonic convergence"
    assert r["observed_order"] == pytest.approx(2.0, rel=1e-6)
    assert r["extrapolated"] == pytest.approx(100.0, rel=1e-9)
    # GCI = 1.25 |(phi1 - phi2) / phi1| / (r^p - 1) = 1.25 * (12 / 104) / 3
    assert r["gci_fine"] == pytest.approx(1.25 * (12 / 104) / 3)
    assert r["warnings"] == []


def test_richardson_recovers_order_with_a_varying_ratio():
    h = (1.0, 1.5, 2.6)
    phi = tuple(smooth(x, p=1.5) for x in h)
    r = convergence.richardson(phi, h)
    assert r["observed_order"] == pytest.approx(1.5, rel=1e-4)
    assert r["extrapolated"] == pytest.approx(100.0, rel=1e-4)


def test_small_refinement_ratio_is_warned():
    h = (1.0, 1.1, 2.0)
    r = convergence.richardson(tuple(smooth(x) for x in h), h)
    assert r["warnings"] and "below 1.3" in r["warnings"][0]


def test_singular_peak_diverges_and_gets_no_extrapolation():
    """A stress that grows like h^-0.3 (a singular corner field) never settles: R > 1."""
    h = (1.0, 2.0, 4.0)
    phi = tuple(500.0 * x**-0.3 for x in h)
    r = convergence.richardson(phi, h)
    assert r["convergence"] == "monotonic divergence" and r["ratio_R"] > 1
    assert r["extrapolated"] is None and r["gci_fine"] is None and r["observed_order"] is None


def test_classify_oscillation_and_no_change():
    assert convergence.classify(100.0, 98.0, 103.0)[0] == "oscillatory convergence"
    assert convergence.classify(100.0, 90.0, 95.0)[0] == "oscillatory divergence"
    assert convergence.classify(5.0, 5.0, 5.0) == ("unchanged", None)
    r = convergence.richardson((5.0, 5.0, 5.0), (1.0, 2.0, 4.0))
    assert r["gci_fine"] == 0.0 and r["extrapolated"] == 5.0


def test_assess_orders_levels_coarse_to_fine_and_uses_the_three_finest():
    h = [1.0, 4.0, 2.0, 8.0]  # given in any order
    vals = [smooth(x) for x in h]
    a = convergence.assess(vals, h)
    assert a["h_coarse_to_fine_mm"] == [8.0, 4.0, 2.0, 1.0]
    assert a["values_coarse_to_fine"] == [smooth(8.0), smooth(4.0), smooth(2.0), smooth(1.0)]
    assert a["monotonic_increase"] is False
    assert a["richardson"]["extrapolated"] == pytest.approx(100.0)
    assert convergence.assess([1.0, 2.0], [2.0, 1.0])["richardson"] is None


def test_singularity_verdict():
    h = [4.0, 2.0, 1.0]
    singular = convergence.assess([500.0 * x**-0.3 for x in h], h)
    assert convergence.singularity_verdict(singular, [True, True, True])["status"] == "singular"
    assert convergence.singularity_verdict(singular, [True, False, True])["status"] == "not_detected"
    two = convergence.assess([400.0, 450.0], [2.0, 1.0])
    assert convergence.singularity_verdict(two, [True, True])["status"] == "suspected"
    settling = convergence.assess([smooth(x) for x in h], h)  # falls toward 100: not singular
    assert convergence.singularity_verdict(settling, [True, True, True])["status"] == "not_detected"
    wobbly = convergence.assess([103.0, 98.0, 110.0], h)  # oscillatory divergence at the bore
    assert convergence.singularity_verdict(wobbly, [True, True, True])["status"] == "suspected"


def test_circle_fit_clusters_and_distance_to_bores():
    t = np.linspace(0, 2 * math.pi, 24, endpoint=False)
    a = np.column_stack([50 + 15 * np.cos(t), 40 + 15 * np.sin(t)])
    b = np.column_stack([250 + 11 * np.cos(t), 40 + 11 * np.sin(t)])
    cx, cy, r, rms = convergence.fit_circle(a)
    assert (cx, cy, r) == pytest.approx((50.0, 40.0, 15.0)) and rms < 1e-9
    labels = convergence.cluster_points(np.vstack([a, b]), link_mm=10.0)
    assert len(set(labels[:24])) == 1 and len(set(labels[24:])) == 1 and labels[0] != labels[24]
    bores = [convergence.Bore(50.0, 40.0, 15.0, 0.0, 24), convergence.Bore(250.0, 40.0, 11.0, 0.0, 24)]
    d = convergence.distance_to_bores(np.array([[50.0, 75.0, 0.0], [270.0, 40.0, 0.0]]), bores)
    assert d == pytest.approx([20.0, 9.0])


def test_element_table_volume_centroid_and_fixed_contact():
    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0), 4: (0.0, 0.0, 1.0)}
    nodes.update({k: (0.0, 0.0, 0.0) for k in range(5, 11)})  # mid-side nodes: unused here
    mesh = calculix.Mesh(nodes=nodes, elements=[[7, *range(1, 11)]], sets={}, quality={"elements": 1})
    table = convergence.element_table(mesh, fixed=[9])
    assert table.volumes[0] == pytest.approx(1 / 6)
    assert table.centroids[0] == pytest.approx([0.25, 0.25, 0.25])
    assert bool(table.touches_fixed[0]) and int(table.ids[0]) == 7


# ---- CalculiX-backed --------------------------------------------------------------------


def plate_graph(length: float, width: float, thickness: float, holes: list[tuple[float, float, float]]):
    loc = SourceLocator(file_id="test", version="v", handle="1A", confidence=1.0)
    nodes = [DesignNode(id="material", kind="material", attributes={"name": "S355JR"}, sources=[loc])]
    edges = []
    for role, value in (("length", length), ("width", width), ("thickness", thickness)):
        nodes.append(
            DesignNode(
                id=f"plate.{role}",
                kind="parameter",
                attributes={"role": role, "value_mm": value},
                sources=[loc],
            )
        )
    for i, (x, y, d) in enumerate(holes, start=1):
        nodes.append(DesignNode(id=f"hole{i}", kind="feature", feature_type="hole", sources=[loc]))
        for key, value in (("x", x), ("y", y), ("diameter", d)):
            nodes.append(
                DesignNode(
                    id=f"hole{i}.{key}",
                    kind="parameter",
                    attributes={"name": key, "value_mm": value},
                    sources=[loc],
                )
            )
            edges.append(DesignEdge(source=f"hole{i}", target=f"hole{i}.{key}", relation="has_parameter"))
    return DesignGraph(nodes=nodes, edges=edges)


@needs_tools
def test_two_coarse_levels_on_a_small_plate(tmp_path):
    """A 260 x 250 x 20 mm plate with four 26 mm bores at two coarse levels of block 6's rule."""
    import cadquery as cq

    length, width, t, d = 260.0, 250.0, 20.0, 26.0
    holes = [(50.0, 50.0, d), (210.0, 50.0, d), (50.0, 200.0, d), (210.0, 200.0, d)]
    body = cq.Workplane("XY").box(length, width, t, centered=False)
    for x, y, dia in holes:
        body = body.cut(cq.Workplane("XY").center(x, y).circle(dia / 2).extrude(t + 2).translate((0, 0, -1)))
    step = tmp_path / "plate.step"
    cq.exporters.export(body, str(step))

    study = convergence.run_study(
        step.read_bytes(), plate_graph(length, width, t, holes), factors=(2.0, 1.41), step_uri="plate.step"
    )
    levels = study["levels"]
    assert [lv["factor"] for lv in levels] == [2.0, 1.41]
    assert levels[0]["size_max_mm"] == pytest.approx(20.0)  # min(20, 26) / 2 * 2
    assert all(len(lv["bores"]) == 4 for lv in levels)
    assert all(abs(b["radius"] - d / 2) < 0.5 and b["rms_mm"] < 0.5 for lv in levels for b in lv["bores"])
    assert levels[1]["elements"] > levels[0]["elements"]
    assert all(lv["high_order_optimize"] == mesh_check.HIGH_ORDER_OPTIMIZE for lv in levels)
    for lv in levels:
        peak = lv["peak_von_mises"]
        assert peak["value_MPa"] > 0 and peak["location"]["file_id"] == study["inputs"]["step"]["file_id"]
        assert all(a["value_MPa"] <= peak["value_MPa"] for a in lv["away_peak"])
        assert all(a["distance_to_fixed_bore_mm"] > a["exclusion_mm"] for a in lv["away_peak"])
    q = study["quantities"]
    assert len(q["peak_von_mises_MPa"]["relative_changes"]) == 1
    assert q["peak_von_mises_MPa"]["richardson"] is None  # two levels: no Richardson
    assert study["singularity"]["status"] in ("suspected", "not_detected")
    assert study["inputs"]["load_case_row"]["handle"] == "BP-UPLIFT-ILLUSTRATIVE"
    assert study["inputs"]["material_row"]["handle"] == "S355JR@t<=40"


def test_study_levels_mesh_with_block_6_high_order_optimizer(monkeypatch, tmp_path):
    # Factor 1.0 must be block 6's own first mesh, so every level meshes with block 6's optimiser setting.
    from types import SimpleNamespace

    seen: list[dict] = []

    class Stop(Exception):
        pass

    def fake_mesh_step(step_file, size_max, size_min, timeout, **kw):  # noqa: ANN001, ANN003
        seen.append({"size_max": size_max, "size_min": size_min, **kw})
        raise Stop

    monkeypatch.setattr(calculix, "mesh_step", fake_mesh_step)
    setup = SimpleNamespace(outline={"thickness": 20.0}, holes=[26.0])
    with pytest.raises(Stop):
        convergence._level(tmp_path / "p.step", "sha", "v", setup, 1.0, [20.0], 60.0, None)  # type: ignore[arg-type]
    (call,) = seen
    assert call["high_order_optimize"] == mesh_check.HIGH_ORDER_OPTIMIZE
    assert (call["size_max"], call["size_min"]) == convergence.mesh_sizes(20.0, [26.0])


def test_changes_below_the_noise_share_are_warned():
    h = (1.0, 2.0, 4.0)
    r = convergence.richardson((2.609, 2.608, 2.605), h)
    assert any("numerical noise" in w for w in r["warnings"])
    assert not any("numerical noise" in w for w in convergence.richardson((100.0, 90.0, 70.0), h)["warnings"])


def test_solver_failure_message_keeps_the_error_lines_and_the_tail():
    out = "summary\n" * 50 + " *ERROR in allocation: not enough memory\n" + "x " * 400 + "end"
    msg = convergence.solver_failure(-1073741819, out)
    assert "exit code -1073741819, 0xc0000005" in msg
    assert "*ERROR in allocation: not enough memory" in msg and msg.endswith("end")
    assert convergence.solver_failure(1, "") == "CalculiX failed (exit code 1)"


def fake_level(step_file, step_sha, model_version, setup, factor, exclusions_mm, timeout, threads):  # noqa: ANN001
    """A level of a synthetic singular peak h^-0.3 and a converging displacement; fails below 0.6."""
    if factor < 0.3:
        raise AssertionError("finer levels must not be tried after a failure")
    if factor < 0.6:
        raise RuntimeError("CalculiX failed (exit code 1): *ERROR not enough memory")
    h = factor * 4.0
    away = [
        {"exclusion_mm": d, "elements": 10, "value_MPa": 50.0 + h, "at_zone_edge": False}
        for d in exclusions_mm
    ]
    return {
        "factor": factor,
        "elements": int(1000 / factor**3),
        "nodes": int(2000 / factor**3),
        "h_mm": h,
        "min_scaled_jacobian": 0.2,
        "peak_von_mises": {"value_MPa": 500.0 * h**-0.3, "touches_fixed_node": True, "location": {}},
        "max_displacement_mm": 2.6 - 0.001 * h**2,
        "away_peak": away,
        "footprint_mean_MPa": 20.0,
        "mesh_seconds": 0.1,
        "solve_seconds": 0.1,
    }


def test_a_failed_fine_level_keeps_the_coarser_levels(monkeypatch):
    monkeypatch.setattr(convergence, "_level", fake_level)
    graph = plate_graph(260.0, 250.0, 20.0, [(50.0, 50.0, 26.0)])
    study = convergence.run_study(b"step", graph, factors=(2.0, 1.41, 1.0, 0.5, 0.25))
    assert [lv["factor"] for lv in study["levels"]] == [2.0, 1.41, 1.0]
    assert [f["factor"] for f in study["failed_levels"]] == [0.5]
    assert "not enough memory" in study["failed_levels"][0]["error"]
    assert study["skipped_factors"] == [0.25]
    codes = [f["code"] for f in study["flags"]]
    assert "LEVEL_FAILED" in codes and convergence.SINGULARITY_CODE in codes
    assert study["singularity"]["status"] == "singular"
    assert study["quantities"]["max_displacement_mm"]["richardson"]["convergence"] == "monotonic convergence"
    lines = convergence.summary_lines(study)
    assert any("factor 0.5 failed" in ln for ln in lines) and any(
        "skipped factors: 0.25" in ln for ln in lines
    )


def test_no_solved_level_is_an_error(monkeypatch):
    monkeypatch.setattr(convergence, "_level", fake_level)
    graph = plate_graph(260.0, 250.0, 20.0, [(50.0, 50.0, 26.0)])
    with pytest.raises(RuntimeError, match="no mesh level could be solved"):
        convergence.run_study(b"step", graph, factors=(0.5,))


def test_default_factors_are_the_documented_refinement_sequence():
    """Review 2026-11-27: the default was (2.0, 1.41, 1.0), two coarser levels and none finer."""
    assert convergence.DEFAULT_FACTORS == (1.41, 1.0, 0.71)  # starting values (OD-57, block 6 README)
    assert 1.0 in convergence.DEFAULT_FACTORS and min(convergence.DEFAULT_FACTORS) < 1.0  # it refines
    ratios = [
        a / b for a, b in zip(convergence.DEFAULT_FACTORS, convergence.DEFAULT_FACTORS[1:], strict=False)
    ]
    assert all(r >= convergence.MIN_REFINEMENT_RATIO for r in ratios)
