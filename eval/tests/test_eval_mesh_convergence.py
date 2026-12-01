import argparse
import json
from pathlib import Path

import pytest

from edp_eval.suites import mesh_convergence as suite
from edp_eval.synth.construction import write_construction_set


@pytest.fixture(scope="module")
def golden(tmp_path_factory) -> Path:
    """Drawings 000 to 006 of the construction set (each drawing depends only on its seed and index), so
    the tests run in a fresh clone or CI, where eval/golden/data/ is git-ignored and not generated."""
    out = tmp_path_factory.mktemp("construction")
    write_construction_set(out, 7, seed=2026, uri_prefix="s3://edp-fabric/golden/construction")
    return out


def test_ids_resolve_from_suffix_or_full_id(golden):
    assert suite.resolve_ids(golden, ["006", "con-iso-base_plate-003"]) == [
        "con-iso-base_plate-006",
        "con-iso-base_plate-003",
    ]
    with pytest.raises(SystemExit):
        suite.resolve_ids(golden, ["999"])


def test_variant_argument():
    assert suite._variant("003:30") == ("003", 30.0)
    with pytest.raises(argparse.ArgumentTypeError):
        suite._variant("003")


def test_blocks_1_to_5_give_the_step_and_graph_with_an_override(golden, tmp_path):
    step, graph, uri, timings = suite.build_step(
        golden / "con-iso-base_plate-006.dxf", tmp_path, {"thickness": 30.0}
    )
    assert step.startswith(b"ISO-10303-21") and uri
    assert set(timings) == {"b1_parser", "b2_interpretation", "b4_generation", "b5_opencad"}
    roles = {n.attributes["role"]: n.attributes["value_mm"] for n in graph.nodes if n.attributes.get("role")}
    assert roles["thickness"] == 25.0  # the design graph keeps the drawing's value; the STEP has 30 mm


def fake_study(step, graph, pack, factors, overrides=None, **kw):  # noqa: ANN001, ANN003
    levels = [
        {
            "factor": f,
            "elements": int(1000 / f**3),
            "peak_von_mises": {"value_MPa": 100.0 / f**0.3},
        }
        for f in sorted(factors, reverse=True)
    ]
    return {
        "allowable_MPa": 355.0,
        "inputs": {"outline_mm": {"thickness": (overrides or {}).get("thickness", 25.0)}},
        "levels": levels,
        "quantities": {
            "peak_von_mises_MPa": {
                "relative_changes": [0.1, 0.1],
                "richardson": {"convergence": "monotonic divergence"},
            }
        },
        "singularity": {"status": "singular", "reason": "test"},
    }


def test_suite_report_wiring_without_a_solver(golden, tmp_path, monkeypatch):
    calls = []

    def build(dxf, work, overrides=None):  # noqa: ANN001, ANN202
        calls.append((dxf.name, overrides))
        return b"ISO-10303-21;", None, "uri", {"b1_parser": 0.1}

    monkeypatch.setattr(suite, "build_step", build)
    monkeypatch.setattr(suite.convergence, "run_study", fake_study)
    monkeypatch.setattr(suite.convergence, "summary_lines", lambda study: ["ok"])
    out = tmp_path / "report.json"
    code = suite.main(
        [
            "--golden",
            str(golden),
            "--ids",
            "006",
            "--variant",
            "006:30",
            "--factors",
            "2",
            "1",
            "--out",
            str(out),
        ]
    )
    report = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0 and report["target"] is None and report["errors"] == []
    assert calls == [
        ("con-iso-base_plate-006.dxf", None),
        ("con-iso-base_plate-006.dxf", {"thickness": 30.0}),
    ]
    first, variant = report["summary"]
    assert first["factors"] == [2.0, 1.0] and first["singularity"] == "singular"
    assert first["margin_from_peak"][0] == pytest.approx(355.0 / (100.0 / 2**0.3), abs=1e-3)
    assert variant["thickness_mm"] == 30.0
    assert first["peak_von_mises_MPa"]["convergence"] == "monotonic divergence"


def test_long_errors_keep_head_and_tail():
    exc = RuntimeError("CalculiX failed: " + "summary " * 300 + "*ERROR not enough memory")
    text = suite._short(exc)
    assert len(text) < 1000 and text.startswith("RuntimeError: CalculiX failed")
    assert text.endswith("*ERROR not enough memory")
    assert suite._short(ValueError("short")) == "ValueError: short"
