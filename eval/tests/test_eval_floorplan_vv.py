"""Floor-plan validation (stage D6): a read drawing gives the same analysis as the plan it was drawn from."""

from pathlib import Path

from edp_contracts.artifacts.floor_plan import FloorPlan
from edp_eval.suites.floorplan_vv import run, wall_lines

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "data" / "floorplans"


def test_read_drawings_give_the_same_analysis_as_their_labels():
    result = run(GOLDEN)
    s = result["summary"]
    assert s["drawings"] == 12 and s["read"] == 12
    assert s["agree"] == 12 and s["disagree"] == []
    # Some labels draw an exterior wall in pieces that the drawing gives as one line: the same wall, and,
    # since the pieces of one wall line are built by one crew, the same build time.
    assert s["walls_in_pieces"]
    for name in s["walls_in_pieces"]:
        assert result["drawings"][name]["order_ok"]


def test_a_wall_in_pieces_is_the_same_wall_line_as_the_wall_whole():
    import json

    label = json.loads((GOLDEN / "fp-b-010.json").read_text(encoding="utf-8"))["plan"]
    plan = FloorPlan.model_validate(label)
    lines = wall_lines(plan)
    assert len(lines) < len(plan.walls)
    assert abs(sum(lines.values()) - sum(abs(w.end[0] - w.start[0]) + abs(w.end[1] - w.start[1])
                                         for w in plan.walls)) < 1  # fmt: skip
