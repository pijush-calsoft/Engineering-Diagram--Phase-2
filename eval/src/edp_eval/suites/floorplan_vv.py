"""Floor-plan validation (stage D6, OD-89): a plan read from a drawing gives the same analysis as the plan
the drawing was made from.

For each ``fp-*.dxf`` with its label (``fp-*.json``, the plan it was drawn from), the suite reads the drawing
and runs every analysis on both the read plan and the label's plan (rule results, slab panels, component
graph, load path, build order, design intent, rule base, verification), then compares:

- the cross-checks: every one passes on both;
- the component graph: parts by kind and links by relation;
- the load path: members by kind, and the load reaching the foundations (within 1 %);
- the build order: tasks, stages and total days (within 1 %);
- design intent: the same intents, each holding on both or on neither;
- the rules: passes and failures by rule;
- the slabs: panels and the largest deflection (within 1 %);
- the requirements: the same verdict for each.

The labels here are the synthetic set's: the plan each drawing was generated from, not a measured
building. The suite runs unchanged on any folder of drawings with labels, so measured drawings can be
added when there are some (OD-89). Nothing here sets a target: the results are measured, not judged.

Usage: ``uv run python -m edp_eval.suites.floorplan_vv --golden eval/golden/data/floorplans [--out FILE]``
"""

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

from edp_contracts.artifacts.floor_plan import FloorPlan
from edp_floorplan import load_layout
from edp_floorplan.pack import load_json
from edp_floorplan.read import ReadError, read_dxf
from edp_floorplan.verify import Run, analyse, verify

REL_TOL = 0.01
# What changes when one straight wall is drawn in pieces (or read back as one): its parts, its links and its
# strip foundations, nothing else.
PIECE_PARTS = {"wall", "wall_segment"}
PIECE_LINKS = {"bounds", "contains", "joins", "rests_on"}
PIECE_MEMBERS = {"strip_foundation"}


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= REL_TOL * max(abs(a), abs(b), 1e-9)


def wall_lines(plan: FloorPlan) -> dict[str, float]:
    """Straight wall lines: collinear walls that touch, on the same level and of the same kind, are one line.
    Returns the length of each line, keyed by level, kind and position, so a wall in pieces and the same wall
    whole give the same keys."""
    groups: dict[tuple, list[tuple[float, float]]] = {}
    for w in plan.walls:
        (x1, y1), (x2, y2) = w.start, w.end
        if abs(y1 - y2) < 1:  # along x
            key: tuple = (w.level, w.exterior, "y", round(y1))
            span = (min(x1, x2), max(x1, x2))
        elif abs(x1 - x2) < 1:
            key = (w.level, w.exterior, "x", round(x1))
            span = (min(y1, y2), max(y1, y2))
        else:
            key = (w.level, w.exterior, "slope", round(x1), round(y1))
            span = (0.0, math.dist(w.start, w.end))
        groups.setdefault(key, []).append(span)
    out: dict[str, float] = {}
    for key, spans in groups.items():
        spans.sort()
        lo, hi = spans[0]
        for a, b in spans[1:]:
            if a <= hi + 1:
                hi = max(hi, b)
            else:
                out[f"{key}@{round(lo)}"] = hi - lo
                lo, hi = a, b
        out[f"{key}@{round(lo)}"] = hi - lo
    return out


def profile(run: Run) -> dict[str, Any]:
    """What is compared between the two analyses: counts and totals that do not depend on element ids."""
    assert run.graph and run.flows and run.sequence and run.intent and run.checks and run.slabs
    v = verify(run, load_json("residential", "requirements.json"))
    return {
        "cross_checks_failed": sorted(c.id for c in v.cross_checks if c.passed is False),
        "walls": len(run.plan.walls),
        "wall_lines": wall_lines(run.plan),
        "parts": dict(Counter(c.kind for c in run.graph.components)),
        "links": dict(Counter(lk.relation for lk in run.graph.links)),
        "members": dict(Counter(m.kind for m in run.flows.members)),
        "foundations_kN": run.flows.balance.foundations_kN,
        "tasks": len(run.sequence.tasks),
        # tasks other than building a wall or digging its strip foundation, which go with the wall pieces
        "tasks_not_walls": len(run.sequence.tasks)
        - len(run.plan.walls)
        - sum(1 for m in run.flows.members if m.kind == "strip_foundation"),
        "stages": len(run.sequence.stages),
        "days": run.sequence.total_days,
        "intents": {i.id: i.status for i in run.intent.intents},
        "rules": dict(Counter(f"{r.rule}:{'pass' if r.passed else 'fail'}" for r in run.checks.results)),
        "panels": len(run.slabs.panels),
        "deflection_max_mm": max((p.deflection_mm for p in run.slabs.panels), default=0.0),
        "requirements": {r.id: r.verdict for r in v.requirements},
    }


def _same_but(a: dict, b: dict, keys: set[str]) -> bool:
    return all(a.get(k) == b.get(k) for k in (set(a) | set(b)) - keys)


def compare(truth: dict[str, Any], got: dict[str, Any] | None) -> dict[str, Any]:
    if got is None:
        return {"read": False, "agrees": False}
    out: dict[str, Any] = {
        "read": True,
        "cross_checks_ok": not truth["cross_checks_failed"] and not got["cross_checks_failed"],
        "parts_ok": truth["parts"] == got["parts"],
        "links_ok": truth["links"] == got["links"],
        "members_ok": truth["members"] == got["members"],
        "loads_ok": _close(truth["foundations_kN"], got["foundations_kN"]),
        "order_ok": truth["tasks"] == got["tasks"]
        and truth["stages"] == got["stages"]
        and _close(truth["days"], got["days"]),
        "intents_ok": truth["intents"] == got["intents"],
        "rules_ok": truth["rules"] == got["rules"],
        "slabs_ok": truth["panels"] == got["panels"]
        and _close(truth["deflection_max_mm"], got["deflection_max_mm"]),
        "requirements_ok": truth["requirements"] == got["requirements"],
    }
    # The same wall lines, cut into a different number of walls: only the wall parts and what hangs on them
    # may differ, and the comparison is made on the wall lines instead.
    lines_same = set(truth["wall_lines"]) == set(got["wall_lines"]) and all(
        _close(truth["wall_lines"][k], got["wall_lines"][k]) for k in truth["wall_lines"]
    )
    out["wall_lines_ok"] = lines_same
    if lines_same and truth["walls"] != got["walls"]:
        out["walls_in_pieces"] = [truth["walls"], got["walls"]]
        out["parts_ok"] = _same_but(truth["parts"], got["parts"], PIECE_PARTS)
        out["links_ok"] = _same_but(truth["links"], got["links"], PIECE_LINKS)
        out["members_ok"] = _same_but(truth["members"], got["members"], PIECE_MEMBERS)
        out["order_ok"] = (
            truth["tasks_not_walls"] == got["tasks_not_walls"]
            and truth["stages"] == got["stages"]
            and _close(truth["days"], got["days"])
        )
    out["agrees"] = all(v for k, v in out.items() if k.endswith("_ok"))
    # Where they differ, say how, so a failure can be followed up.
    diffs: dict[str, Any] = {}
    for key in ("parts", "links", "members", "intents", "rules", "requirements"):
        a, b = truth[key], got[key]
        if a != b:
            diffs[key] = {k: [a.get(k), b.get(k)] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}
    for key in ("foundations_kN", "days", "deflection_max_mm"):
        if not _close(truth[key], got[key]):
            diffs[key] = [truth[key], got[key]]
    if diffs:
        out["differences"] = diffs
    if got["cross_checks_failed"] or truth["cross_checks_failed"]:
        out["cross_checks_failed"] = {
            "label": truth["cross_checks_failed"],
            "read": got["cross_checks_failed"],
        }
    return out


def run(golden: Path, only: list[str] | None = None) -> dict[str, Any]:
    layout = load_layout()
    reading = load_json("residential", "reading.json")
    per: dict[str, Any] = {}
    for dxf in sorted(golden.glob("fp-*.dxf")):
        if only and dxf.stem not in only:
            continue
        label = json.loads(dxf.with_suffix(".json").read_text(encoding="utf-8"))
        truth = profile(analyse(FloorPlan.model_validate(label["plan"]), plan_uri=f"label://{dxf.stem}"))
        try:
            res = read_dxf(dxf.read_bytes(), dxf.stem, "synthetic", reading, layout)
            got: dict[str, Any] | None = profile(analyse(res.plan, plan_uri=f"read://{dxf.stem}"))
        except ReadError:
            got = None
        per[dxf.stem] = compare(truth, got) | {"style": label["style"]}
    return {"drawings": per, "summary": summarise(per)}


def summarise(per: dict[str, Any]) -> dict[str, Any]:
    rows = list(per.values())
    keys = (
        "cross_checks_ok", "wall_lines_ok", "parts_ok", "links_ok", "members_ok", "loads_ok", "order_ok",
        "intents_ok", "rules_ok", "slabs_ok", "requirements_ok",
    )  # fmt: skip
    return {
        "drawings": len(rows),
        "read": sum(1 for r in rows if r["read"]),
        "agree": sum(1 for r in rows if r["agrees"]),
        **{k.removesuffix("_ok"): sum(1 for r in rows if r.get(k)) for k in keys},
        "walls_in_pieces": sorted(name for name, r in per.items() if "walls_in_pieces" in r),
        "disagree": sorted(name for name, r in per.items() if not r["agrees"]),
    }


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m edp_eval.suites.floorplan_vv", description=__doc__)
    ap.add_argument("--golden", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    result = run(args.golden)
    print(json.dumps(result["summary"], indent=2))
    if args.out:
        args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
