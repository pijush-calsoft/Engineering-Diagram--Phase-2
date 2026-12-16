"""Floor-plan phase B blocks (OD-79): rule checks, slab checks and the signed-off report.

Pipeline after ``fp_design``: ``fp_checks`` (``plan_checks``) -> ``fp_structure`` (``slab_checks``) ->
``fp_report`` (``report``, ``docx``, ``pdf``). A failed rule or a slab panel past its limit stops the
run for review; the report always stops for an engineer's sign-off, and approving it writes the locked
signed copy (``edp_orchestrator.signoff``, OD-77).
"""

import json
import os
import time
from pathlib import Path
from typing import Any

from edp_b8_report.docx_writer import to_docx
from edp_b8_report.layout import signed_status
from edp_b8_report.pdf_writer import to_pdf
from edp_b8_report.signed import render_signed
from edp_contracts import Artifact, BlockRequest, BlockResult, Flag
from edp_contracts.artifacts.floor_plan import SCHEMA_VERSION, FloorPlan, PlanChecks, SlabChecks
from edp_contracts.artifacts.report import SCHEMA_VERSION as REPORT_SCHEMA
from edp_contracts.artifacts.report import Report
from edp_floorplan.knowledge import domain_knowledge, load_pack
from edp_floorplan.pack import PACK, PackError, load_json
from edp_floorplan.report import SECTION_TITLES, compose
from edp_floorplan.rules import check_rules
from edp_floorplan.structure import Solver, check_slabs
from edp_kit import ArtifactStore


class _StoreBlock:
    name = ""

    def __init__(self, store: ArtifactStore | None = None) -> None:
        self._store = store

    @property
    def store(self) -> ArtifactStore:
        if self._store is None:
            from edp_fabric import FabricStore  # entry-point loading: local Fabric (ADR-0008)

            data_dir = os.environ.get("EDP_DATA_DIR")
            if not data_dir:
                raise RuntimeError(f"{self.name} needs a store, or EDP_DATA_DIR set to the local data folder")
            self._store = FabricStore(Path(data_dir) / "fabric")
        return self._store

    def _input(self, req: BlockRequest, kind: str) -> Artifact | None:
        arts = [a for a in req.inputs if a.kind == kind and not a.uri.startswith("skipped://")]
        return arts[0] if len(arts) == 1 else None

    def _failed(self, req: BlockRequest, code: str, message: str) -> BlockResult:
        return BlockResult(
            run_id=req.run_id,
            status="failed",
            outputs=[],
            flags=[Flag(code=code, message=message, severity="block")],
            metrics={},
        )


def _pack(req: BlockRequest) -> str:
    return str(req.params.get("domain_pack") or PACK)


class FloorPlanChecks(_StoreBlock):
    """``fp_checks``: room and layout rules from the pack's ``rules.json`` (illustrative, OD-80)."""

    name = "fp_checks"
    version = "0.1.0"
    accepts = {"floor_plan"}
    produces = {"plan_checks"}

    def run(self, req: BlockRequest) -> BlockResult:
        started = time.perf_counter()
        art = self._input(req, "floor_plan")
        if art is None:
            return self._failed(req, "PLAN_MISSING", "expected one floor_plan input")
        try:
            pack = load_json(_pack(req), "rules.json")
            plan = FloorPlan.model_validate_json(self.store.read(art.uri))
            try:
                knowledge = domain_knowledge(load_pack(_pack(req)), plan)
            except PackError:
                knowledge = None  # a pack without knowledge.json: the rules run without reasons
            result = check_rules(plan, pack, art.uri, knowledge)
        except PackError as exc:
            return self._failed(req, "PACK_INVALID", str(exc))
        uri = self.store.write(req.run_id, self.name, "plan_checks.json", result.model_dump_json().encode())
        flags = [
            Flag(
                code="RULE_FAILED",
                message=r.message,
                severity="review",
                target=r.sources[0] if r.sources else None,
            )
            for r in result.results
            if not r.passed
        ]
        if pack.illustrative:
            flags.append(
                Flag(
                    code="ILLUSTRATIVE_RULES",
                    message="Room and layout rules are illustrative, not a building code (OD-80)",
                    severity="info",
                    target=pack.locator(),
                )
            )
        return BlockResult(
            run_id=req.run_id,
            status="needs_review" if result.failed else "ok",
            outputs=[
                Artifact(
                    kind="plan_checks",
                    uri=uri,
                    schema_version=SCHEMA_VERSION,
                    sources=[*art.sources, pack.locator()],
                )
            ],
            flags=flags,
            metrics={
                "passed": result.passed,
                "failed": result.failed,
                "rules_sha256": pack.sha256,
                "seconds": round(time.perf_counter() - started, 4),
            },
        )


class SlabCheck(_StoreBlock):
    """``fp_structure``: deflection of every floor and roof slab panel (CalculiX; OD-81)."""

    name = "fp_structure"
    version = "0.1.0"
    accepts = {"floor_plan"}
    produces = {"slab_checks"}

    def __init__(self, store: ArtifactStore | None = None, solve: Solver | None = None) -> None:
        super().__init__(store)
        self._solve = solve

    def run(self, req: BlockRequest) -> BlockResult:
        started = time.perf_counter()
        art = self._input(req, "floor_plan")
        if art is None:
            return self._failed(req, "PLAN_MISSING", "expected one floor_plan input")
        try:
            pack = load_json(_pack(req), "structure.json")
            plan = FloorPlan.model_validate_json(self.store.read(art.uri))
            result = check_slabs(plan, pack, art.uri, self._solve)
        except PackError as exc:
            return self._failed(req, "PACK_INVALID", str(exc))
        except (RuntimeError, OSError) as exc:  # a CalculiX run that failed or timed out
            return self._failed(req, "SOLVER_FAILED", str(exc)[:500])
        uri = self.store.write(req.run_id, self.name, "slab_checks.json", result.model_dump_json().encode())
        flags = [
            Flag(
                code="DEFLECTION_OVER_LIMIT",
                message=f"Slab over {p.room_name}: {p.deflection_mm:.2f} mm against {p.limit_mm:.2f} mm "
                f"(margin {p.margin:.2f})",
                severity="review",
                target=p.sources[0],
            )
            for p in result.panels
            if p.margin < 1
        ]
        if any(p.method == "navier" for p in result.panels):
            flags.append(
                Flag(
                    code="SOLVER_UNAVAILABLE",
                    message="CalculiX not found: slab deflections are the thin-plate (Navier) solution only",
                    severity="review",
                )
            )
        flags.append(
            Flag(
                code="ILLUSTRATIVE_LOADS",
                message="Slab loads and limits are illustrative, and the model is linear and "
                "uncracked (OD-81)",
                severity="info",
                target=pack.locator(),
            )
        )
        stopping = [f for f in flags if f.severity != "info"]
        worst = min((p.margin for p in result.panels), default=None)
        return BlockResult(
            run_id=req.run_id,
            status="needs_review" if stopping else "ok",
            outputs=[
                Artifact(
                    kind="slab_checks",
                    uri=uri,
                    schema_version=SCHEMA_VERSION,
                    sources=[*art.sources, pack.locator()],
                )
            ],
            flags=flags,
            metrics={
                "panels": len(result.panels),
                "min_margin": worst,
                "structure_sha256": pack.sha256,
                "solver_version": result.solver_version,
                "seconds": round(time.perf_counter() - started, 3),
            },
        )


class PlanReport(_StoreBlock):
    """``fp_report``: the fact-checked floor-plan report, DOCX and PDF, ending in a sign-off stop."""

    name = "fp_report"
    version = "0.1.0"
    accepts = {"floor_plan", "plan_checks", "slab_checks"}
    produces = {"report", "docx", "pdf"}

    def run(self, req: BlockRequest) -> BlockResult:
        started = time.perf_counter()
        arts = {k: self._input(req, k) for k in self.accepts}
        missing = sorted(k for k, a in arts.items() if a is None)
        if missing:
            return self._failed(req, "INPUT_MISSING", f"the report needs {', '.join(missing)}")
        docs = {k: json.loads(self.store.read(a.uri)) for k, a in arts.items() if a is not None}
        plan = docs["floor_plan"]
        brief = None
        if plan.get("brief_uri"):
            try:
                brief = json.loads(self.store.read(plan["brief_uri"]))
            except (OSError, ValueError, KeyError):
                brief = None
        composed = compose(req.run_id, plan, docs["plan_checks"], docs["slab_checks"], brief)
        if composed.problems:
            return BlockResult(
                run_id=req.run_id,
                status="failed",
                outputs=[],
                flags=[
                    Flag(code="FACT_CHECK_FAILED", message=p, severity="block") for p in composed.problems
                ],
                metrics={"problems": composed.problems},
            )
        checks, slabs = docs["plan_checks"], docs["slab_checks"]
        meta: dict[str, Any] = {
            "title": f"Floor-plan report: {plan['name']}",
            "rows": [
                ("Domain pack", checks["pack"]),
                ("Rules file", checks["rules_sha256"][:16]),
                ("Structure file", slabs["structure_sha256"][:16]),
            ],
            "section_titles": SECTION_TITLES,
            "domain_pack": checks["pack"],
        }
        report = composed.report
        write = self.store.write
        report_uri = write(req.run_id, self.name, "report.json", report.model_dump_json().encode())
        docx_uri = write(req.run_id, self.name, "report.docx", to_docx(report, meta))
        pdf_uri = write(
            req.run_id, self.name, "report.pdf", to_pdf(report.model_copy(update={"format": "pdf"}), meta)
        )
        sources = [s for a in arts.values() if a is not None for s in a.sources]
        return BlockResult(
            run_id=req.run_id,
            status="needs_review",
            outputs=[
                Artifact(kind="report", uri=report_uri, schema_version=REPORT_SCHEMA, sources=sources),
                Artifact(kind="docx", uri=docx_uri, schema_version="file", sources=sources),
                Artifact(kind="pdf", uri=pdf_uri, schema_version="file", sources=sources),
            ],
            flags=[
                Flag(
                    code="SIGN_OFF_REQUIRED",
                    message="the floor-plan report is a draft until an engineer approves it",
                    severity="review",
                )
            ],
            metrics={
                "claims": len(report.claims),
                "traced": len(report.claims),
                "document_meta": meta,
                "seconds": round(time.perf_counter() - started, 3),
            },
        )

    def render_signed(
        self, report_json: bytes, meta: dict[str, Any], reviewer: str, date: str
    ) -> tuple[bytes, bytes, str]:
        """The signed copy, for ``edp_orchestrator.signoff`` (OD-77)."""
        docx, pdf = render_signed(Report.model_validate_json(report_json), meta, reviewer, date)
        lead, rest = signed_status(" ".join(reviewer.split()), date)
        return docx, pdf, lead + rest


__all__ = ["FloorPlanChecks", "PlanChecks", "PlanReport", "SlabCheck", "SlabChecks"]
