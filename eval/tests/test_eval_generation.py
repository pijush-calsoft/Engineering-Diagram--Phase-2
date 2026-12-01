"""Generation suite (plan Phase 4 exit criteria, acceptance-criteria.md §5) on a small synthetic set."""

from edp_eval.suites import generation
from edp_eval.synth import write_set
from edp_eval.synth.labels import SyntheticLabel


def label_of(tmp_path, family: str) -> SyntheticLabel:
    write_set(tmp_path, 4, seed=2026, uri_prefix="s3://edp-fabric/golden/test")
    path = next(tmp_path.glob(f"*-{family}-*.labels.json"))
    return SyntheticLabel.model_validate_json(path.read_text(encoding="utf-8"))


def test_truth_and_parameter_accuracy_use_template_names_in_mm(tmp_path):
    label = label_of(tmp_path, "bracket")
    scalars, holes = generation.truth(label)
    assert set(scalars) == {"flange_a", "flange_b", "width", "thickness", "bend_radius"} and len(holes) == 1
    x, y, d = holes[0]
    params = {**scalars, "hole7_x": x, "hole7_y": y, "hole7_diameter": d}  # numbering does not matter
    assert generation.parameter_accuracy(params, label, 1e-6) == (8, 8, [])
    wrong = {**params, "thickness": scalars["thickness"] + 0.5, "hole7_diameter": d + 1}
    correct, total, misses = generation.parameter_accuracy(wrong, label, 1e-6)
    assert (correct, total) == (4, 8) and misses[0] == "thickness" and "extra hole" in misses[-1]


def test_traced_needs_the_dimension_handle_and_its_value(tmp_path):
    label = label_of(tmp_path, "bracket")
    dim = next(d for d in label.dimensions if d.target == "bracket.flange_a")
    k = 25.4 if label.units == "in" else 1.0
    assert generation.traced("flange_a", dim.value * k, dim.handle, label, 1e-6)
    assert not generation.traced("flange_a", dim.value * k + 1, dim.handle, label, 1e-6)
    assert not generation.traced("flange_a", dim.value * k, "NOPE", label, 1e-6)


def test_suite_scores_plates_and_brackets_through_blocks_1_to_5(tmp_path):
    write_set(tmp_path, 4, seed=2026, uri_prefix="s3://edp-fabric/golden/test")
    result = generation.run(tmp_path, 1e-6, workers=4)
    assert result["overall"]["drawings"] == 4
    assert set(result["by_group"]) >= {"plate", "bracket"}
    for row in result["drawings"]:
        assert row["template"] == ("bracket-0.1.0" if row["family"] == "bracket" else "plate-0.1.0")
        assert row["pack"] == ("sheet_metal" if row["family"] == "bracket" else "construction")
        assert row["valid_solid"] and row["checks"] == row["checks_passed"], row
        assert row["truth_values_correct"] == row["truth_values"], row["truth_misses"]
    overall = result["overall"]
    assert overall["parameters_with_locator"] == 1.0 and overall["parameters_traced_to_dimension"] == 1.0
    assert all(result["targets_met"].values())
