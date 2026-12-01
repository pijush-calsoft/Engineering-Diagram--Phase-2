"""Mesh convergence suite for block 6 on construction golden drawings (OD-57; plan §7 Solvers
"mesh convergence", tracked with no target; acceptance-criteria.md §6).

For each drawing: block 1 parses the DXF, block 2 builds the design graph, block 4 renders the
plate template (with the run's thickness override, if any) and block 5 builds and checks the STEP,
all on a throw-away local Fabric. Block 3 is not run: it adds similar parts and corroboration and
does not change the design graph blocks 4 to 6 read. Block 6's pipeline then runs at each factor
of its mesh size rule (``edp_b6_solvers.convergence``), and the suite writes one JSON report.

No target is set (the plan has none); the report says per drawing whether the peak sits on the
fixed-bore singularity and how the stresses away from the bores and the displacement converge.

Usage::

    uv run python -m edp_eval.suites.mesh_convergence --golden eval/golden/data/construction \\
        --ids 006 003 000 --variant 003:30 --out var/mesh-convergence.json

``--ids`` takes full ids or their last digits; ``--variant ID:T`` adds a run with the plate
thickness overridden to T mm (the console's re-run, OD-63). ``--factors`` sets the refinement
factors (starting values, OD-57); ``--threads`` limits CalculiX's threads on a shared machine.
"""

import argparse
import json
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from edp_b1_parser.block import DrawingParser
from edp_b2_interpretation.block import Interpretation
from edp_b4_generation.block import Generation
from edp_b5_opencad.block import OpenCadAdapters
from edp_b6_solvers import convergence
from edp_contracts import Artifact, BlockRequest
from edp_contracts.artifacts.design_graph import DesignGraph
from edp_fabric import FabricStore

PACK = "construction"


class PipelineError(RuntimeError):
    pass


def resolve_ids(golden: Path, ids: Sequence[str]) -> list[str]:
    """Full drawing ids for ``ids``, which may be full ids or a unique suffix such as ``003``."""
    known = sorted(p.name[: -len(".labels.json")] for p in golden.glob("*.labels.json"))
    out = []
    for i in ids:
        hits = [k for k in known if k == i or k.endswith(f"-{i}")]
        if len(hits) != 1:
            raise SystemExit(f"{i!r} matches {len(hits)} drawings in {golden}")
        out.append(hits[0])
    return out


def build_step(
    dxf: Path, work: Path, overrides: dict[str, float] | None = None
) -> tuple[bytes, DesignGraph, str, dict[str, Any]]:
    """Blocks 1, 2, 4 and 5 on a local Fabric: the STEP bytes, the design graph, the STEP URI and timings."""
    fabric = FabricStore(work / "fabric")
    upload = fabric.ingest(dxf.name, dxf.read_bytes(), uploader="eval")
    params: dict[str, Any] = {"domain_pack": PACK}
    if overrides:
        params["overrides"] = overrides
    run_id = f"conv-{dxf.stem}"
    arts: list[Artifact] = [upload.as_artifact()]
    timings: dict[str, Any] = {}
    graph_art: Artifact | None = None
    for block in (DrawingParser(fabric), Interpretation(fabric), Generation(fabric), OpenCadAdapters(fabric)):
        t0 = time.perf_counter()
        result = block.run(BlockRequest(run_id=run_id, inputs=arts, params=params))
        timings[block.name] = round(time.perf_counter() - t0, 2)
        blocking = [f for f in result.flags if f.severity == "block"]
        if result.status == "failed" or blocking or not result.outputs:
            raise PipelineError(f"{block.name}: {result.status} {[f.code for f in result.flags]}")
        if block.name == "b2_interpretation":
            graph_art = result.outputs[0]
        arts = list(result.outputs)
    step_art = next(a for a in arts if a.kind == "step")
    if graph_art is None:
        raise PipelineError("block 2 wrote no design graph")
    graph = DesignGraph.model_validate_json(fabric.read(graph_art.uri))
    return fabric.read(step_art.uri), graph, step_art.uri, timings


def run_case(
    golden: Path,
    drawing_id: str,
    factors: Sequence[float],
    thickness: float | None,
    threads: int | None,
    budget_s: float | None,
) -> dict[str, Any]:
    overrides = {"thickness": thickness} if thickness else None
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="edp-conv-suite-") as tmp:
        step, graph, step_uri, timings = build_step(golden / f"{drawing_id}.dxf", Path(tmp), overrides)
    study = convergence.run_study(
        step,
        graph,
        PACK,
        factors,
        overrides=overrides,
        step_uri=step_uri,
        threads=threads,
        budget_s=budget_s,
    )
    return {
        "id": drawing_id,
        "thickness_override_mm": thickness,
        "pipeline_seconds": timings,
        "study": study,
        "seconds": round(time.perf_counter() - started, 1),
    }


def headline(case: dict[str, Any]) -> dict[str, Any]:
    """The numbers a reader looks for first, per drawing."""
    study = case["study"]
    levels = study["levels"]
    q = study["quantities"]
    allow = study["allowable_MPa"]
    out: dict[str, Any] = {
        "id": case["id"],
        "thickness_mm": study["inputs"]["outline_mm"].get("thickness"),
        "factors": [lv["factor"] for lv in levels],
        "elements": [lv["elements"] for lv in levels],
        "peak_MPa": [round(lv["peak_von_mises"]["value_MPa"], 1) for lv in levels],
        "margin_from_peak": [round(allow / lv["peak_von_mises"]["value_MPa"], 3) for lv in levels],
        "singularity": study["singularity"]["status"],
        "skipped_factors": study.get("skipped_factors", []),
        "failed_factors": [f["factor"] for f in study.get("failed_levels", [])],
        "seconds": case["seconds"],
    }
    for name, item in q.items():
        rich = item.get("richardson") or {}
        out[name] = {
            "convergence": rich.get("convergence", "two levels" if len(levels) == 2 else None),
            "changes": item["relative_changes"],
            "observed_order": rich.get("observed_order"),
            "extrapolated": rich.get("extrapolated"),
            "gci_fine": rich.get("gci_fine"),
        }
    return out


def run(
    golden: Path,
    ids: Sequence[str],
    variants: Sequence[tuple[str, float]] = (),
    factors: Sequence[float] = convergence.DEFAULT_FACTORS,
    threads: int | None = None,
    budget_s: float | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    cases: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    jobs: list[tuple[str, float | None]] = [(i, None) for i in resolve_ids(golden, ids)]
    jobs += [(resolve_ids(golden, [i])[0], t) for i, t in variants]
    for drawing_id, thickness in jobs:
        try:
            case = run_case(golden, drawing_id, factors, thickness, threads, budget_s)
        except Exception as exc:  # noqa: BLE001 - one failing drawing must not hide the others
            errors.append({"id": drawing_id, "thickness_override_mm": thickness, "error": _short(exc)})
            continue
        cases.append(case)
        print(f"{drawing_id}" + (f" (thickness {thickness:g} mm)" if thickness else ""), file=sys.stderr)
        print("\n".join(convergence.summary_lines(case["study"])), file=sys.stderr)
    return {
        "suite": "mesh_convergence",
        "golden": str(golden),
        "target": None,  # plan §7 tracks mesh convergence with no target
        "factors": sorted(factors, reverse=True),
        "summary": [headline(c) for c in cases],
        "cases": cases,
        "errors": errors,
        "seconds": round(time.perf_counter() - started, 1),
    }


def _short(exc: Exception, limit: int = 900) -> str:
    """The error text, cut in the middle: the head names the failure, the tail usually holds the cause."""
    text = f"{type(exc).__name__}: {exc}"
    return text if len(text) <= limit else f"{text[: limit // 3]} ... {text[-2 * limit // 3 :]}"


def _variant(text: str) -> tuple[str, float]:
    drawing, _, thickness = text.partition(":")
    if not thickness:
        raise argparse.ArgumentTypeError("use ID:THICKNESS, e.g. 003:30")
    return drawing, float(thickness)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m edp_eval.suites.mesh_convergence", description=__doc__)
    parser.add_argument("--golden", type=Path, required=True)
    parser.add_argument("--ids", nargs="+", required=True)
    parser.add_argument("--variant", type=_variant, action="append", default=[], help="ID:THICKNESS_MM")
    parser.add_argument("--factors", type=float, nargs="+", default=list(convergence.DEFAULT_FACTORS))
    parser.add_argument("--threads", type=int, default=None, help="CalculiX threads (default: its own)")
    parser.add_argument(
        "--budget-s", type=float, default=None, help="per drawing; finer levels skipped after"
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    report = run(args.golden, args.ids, args.variant, args.factors, args.threads, args.budget_s)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        json.dumps({"summary": report["summary"], "errors": report["errors"], "seconds": report["seconds"]})
    )
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
