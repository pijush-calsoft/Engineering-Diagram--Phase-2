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
from edp_contracts.artifacts.build_sequence import BuildSequence
from edp_contracts.artifacts.building_flows import BuildingFlows
from edp_contracts.artifacts.building_graph import BuildingGraph
from edp_contracts.artifacts.design_intent import DesignIntent
from edp_contracts.artifacts.domain_knowledge import DomainKnowledge
from edp_contracts.artifacts.floor_plan import SCHEMA_VERSION, FloorPlan, PlanChecks, SlabChecks
from edp_contracts.artifacts.report import SCHEMA_VERSION as REPORT_SCHEMA
from edp_contracts.artifacts.report import Report
from edp_contracts.artifacts.spatial_model import SCHEMA_VERSION as SPATIAL_SCHEMA
from edp_contracts.artifacts.spatial_model import SpatialModel
from edp_contracts.artifacts.verification import SCHEMA_VERSION as VERIFICATION_SCHEMA
from edp_floorplan.knowledge import domain_knowledge, load_pack
from edp_floorplan.pack import PACK, PackError, PackJson, load_json, load_layout
from edp_floorplan.report import SECTION_TITLES, compose
from edp_floorplan.rules import check_rules
from edp_floorplan.space import spatial_model
from edp_floorplan.space import summary as space_summary
from edp_floorplan.structure import Solver, check_slabs
from edp_floorplan.verify import Run, verify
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


class FloorPlanSpace(_StoreBlock):
    """``fp_space``: the plan in three dimensions (stage D8, OD-91), checked by Pascal Editor's vendored code
    (``pascal/``) and by ours side by side (``space.py``).

    A finding of either, or a quantity the two measure differently, stops the run for review. Without
    Node.js or a build of ``pascal/`` ours run alone, and the run says so (``PASCAL_UNAVAILABLE``)."""

    name = "fp_space"
    version = "0.1.0"
    accepts = {"floor_plan", "building_flows"}
    produces = {"spatial_model"}

    def run(self, req: BlockRequest) -> BlockResult:
        started = time.perf_counter()
        art = self._input(req, "floor_plan")
        if art is None:
            return self._failed(req, "PLAN_MISSING", "expected one floor_plan input")
        fart = self._input(req, "building_flows")
        try:
            space = load_json(_pack(req), "space.json")
            layout = load_layout(_pack(req))
            kinds = load_json(_pack(req), "knowledge.json").data.get("room_types", {})
        except PackError as exc:
            return self._failed(req, "PACK_INVALID", str(exc))
        plan = FloorPlan.model_validate_json(self.store.read(art.uri))
        flows = None if fart is None else BuildingFlows.model_validate_json(self.store.read(fart.uri))
        model = spatial_model(plan, kinds, layout, space, flows, art.uri)
        uri = self.store.write(req.run_id, self.name, "spatial_model.json", model.model_dump_json().encode())
        flags = [
            Flag(code=f.code, message=f.message, severity=f.severity)  # type: ignore[arg-type]
            for f in model.findings
        ]
        off = [g for g in model.agreements if g.agree is False]
        if off:
            flags.append(
                Flag(
                    code="SPACE_DISAGREES",
                    message="Pascal's checks and ours measure the plan differently: "
                    + "; ".join(f"{g.statement} ({g.detail})" for g in off),
                    severity="review",
                )
            )
        if space.illustrative:
            flags.append(
                Flag(
                    code="ILLUSTRATIVE_SPACE",
                    message="Stair targets and stacking rules are illustrative, not a building code (OD-80)",
                    severity="info",
                    target=space.locator(),
                )
            )
        review = any(f.severity == "review" for f in flags)
        return BlockResult(
            run_id=req.run_id,
            status="needs_review" if review else "ok",
            outputs=[
                Artifact(
                    kind="spatial_model",
                    uri=uri,
                    schema_version=SPATIAL_SCHEMA,
                    sources=[*art.sources[:1], *model.sources],
                )
            ],
            flags=flags,
            metrics={**space_summary(model), "seconds": round(time.perf_counter() - started, 4)},
        )


class FloorPlanVerify(_StoreBlock):
    """``fp_verify``: the run against the pack's requirements, and its results against one another (stage
    D6, OD-89).

    Takes every artifact the earlier blocks wrote; any but the plan may be missing, and a cross-check that
    needs one says so. A cross-check that fails means the platform contradicts itself and stops the run
    (``CROSS_CHECK_FAILED``). Requirements not met are noted (``REQUIREMENTS_NOT_MET``): the rule and slab
    failures behind them have already stopped the run where they were found."""

    name = "fp_verify"
    version = "0.1.0"
    accepts = {
        "floor_plan",
        "building_graph",
        "building_flows",
        "build_sequence",
        "design_intent",
        "domain_knowledge",
        "plan_checks",
        "slab_checks",
        "spatial_model",
    }
    produces = {"verification"}

    def _read(self, req: BlockRequest, kind: str, model):  # noqa: ANN001, ANN202
        art = self._input(req, kind)
        return None if art is None else model.model_validate_json(self.store.read(art.uri))

    def run(self, req: BlockRequest) -> BlockResult:
        started = time.perf_counter()
        art = self._input(req, "floor_plan")
        if art is None:
            return self._failed(req, "PLAN_MISSING", "expected one floor_plan input")
        run = Run(
            FloorPlan.model_validate_json(self.store.read(art.uri)),
            art.uri,
            graph=self._read(req, "building_graph", BuildingGraph),
            flows=self._read(req, "building_flows", BuildingFlows),
            sequence=self._read(req, "build_sequence", BuildSequence),
            intent=self._read(req, "design_intent", DesignIntent),
            knowledge=self._read(req, "domain_knowledge", DomainKnowledge),
            checks=self._read(req, "plan_checks", PlanChecks),
            slabs=self._read(req, "slab_checks", SlabChecks),
            space=self._read(req, "spatial_model", SpatialModel),
        )
        flags: list[Flag] = []
        try:
            requirements: PackJson | None = load_json(_pack(req), "requirements.json")
        except PackError as exc:
            requirements = None
            flags.append(
                Flag(
                    code="REQUIREMENTS_SKIPPED",
                    severity="info",
                    message=f"The pack has no requirements, so only the cross-checks ran: {exc}",
                )
            )
        result = verify(run, requirements)
        uri = self.store.write(req.run_id, self.name, "verification.json", result.model_dump_json().encode())
        failed = [c for c in result.cross_checks if c.passed is False]
        if failed:
            flags.append(
                Flag(
                    code="CROSS_CHECK_FAILED",
                    message=f"{len(failed)} of the run's results disagree with one another: "
                    + "; ".join(f"{c.statement} ({c.detail})" for c in failed[:5]),
                    severity="review",
                )
            )
        unmet = [r for r in result.requirements if r.verdict == "not_met"]
        if unmet:
            flags.append(
                Flag(
                    code="REQUIREMENTS_NOT_MET",
                    message=f"{len(unmet)} of {len(result.requirements)} requirements are not met: "
                    + "; ".join(f"{r.id} {r.statement}" for r in unmet[:5]),
                    severity="info",
                )
            )
        sources = [art.sources[0]] if art.sources else []
        return BlockResult(
            run_id=req.run_id,
            status="needs_review" if failed else "ok",
            outputs=[
                Artifact(
                    kind="verification",
                    uri=uri,
                    schema_version=VERIFICATION_SCHEMA,
                    sources=[*sources, *result.sources],
                )
            ],
            flags=flags,
            metrics={**result.summary, "seconds": round(time.perf_counter() - started, 4)},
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
