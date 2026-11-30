"""Block 8, Insight and report, as a plug-in (plan §3, Phase 6): Run Store records in,
``report`` (JSON) and its DOCX and PDF out.

1. Builds the Run Store for the run: ``margins`` and ``solver_runs`` from block 6, the design
   graph, the title block, the domain-pack files the solver used, and block 7's ``envelope`` when
   there is one. A pack file whose hash differs from the one recorded by the solver run blocks the
   report (``PACK_CHANGED``). The envelope is optional: when block 7 is a stub or passed the run
   through (a placeholder URI), the report is still written and its envelope section says
   "Not computed". An envelope that is not an ``Envelopes`` record blocks the report
   (``BAD_ENVELOPE``).
2. Composes the descriptive and diagnostic report from templates (``compose``), then has a language
   model rewrite chosen sections as prose through the Model Gateway, with every number behind a
   placeholder that code fills in, and has an LLM judge check the rewrite (``narrative``; OD-6,
   OD-66). Without a configured gateway the template text stays, with no flag.
3. Fact-checks the final report (``factcheck``). Any problem blocks release: no DOCX or PDF is written and
   the run stops for a person (plan Phase 6 Insight task 3; deck slide 40).
4. Otherwise writes the DOCX and the PDF (Typst, ADR-0011) and asks for engineer sign-off: the
   run pauses at review, and approving it is the sign-off (deck slide 77 "Signed copies are
   locked"; OD-40 open on wording). The orchestrator then writes the locked signed copy
   (``edp_b8_report.signed``, ``edp_orchestrator.signoff``; OD-77).
"""

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from edp_b8_report import envelope, narrative
from edp_b8_report.compose import Composed, compose_parts
from edp_b8_report.docx_writer import to_docx
from edp_b8_report.factcheck import RunStore, check
from edp_b8_report.pdf_writer import to_pdf
from edp_b8_report.signed import render_signed, signed_status
from edp_contracts import Artifact, BlockRequest, BlockResult, Flag
from edp_contracts.artifacts.report import SCHEMA_VERSION, Report
from edp_gateway import Gateway, GatewayConfig
from edp_kit import ArtifactStore, OverrideError, is_placeholder, overrides, pass_through, skip_reason

REPO_PACKS = Path(__file__).resolve().parents[4] / "domain_packs"
# Inputs the report can do without: a placeholder here does not make block 8 pass the run through.
OPTIONAL_INPUTS = frozenset({"envelope"})


def _packs_root() -> Path:
    env = os.environ.get("EDP_DOMAIN_PACKS", "").strip()
    return Path(env) if env else REPO_PACKS


class InsightReport:
    name = "b8_report"
    version = "0.1.0"
    accepts = {"margins", "solver_runs", "design_graph", "geometry", "envelope"}
    produces = {"report", "docx", "pdf"}

    def __init__(self, store: ArtifactStore | None = None, gateway: Gateway | None = None) -> None:
        self._store = store
        self._gateway = gateway

    def gateway(self) -> tuple[Gateway | None, str | None]:
        """The Model Gateway for the narrative, created on first use from ``.env`` and the environment,
        or None and the reason it cannot be used (no key, no "text" model)."""
        if self._gateway is None:
            try:
                cfg = GatewayConfig.load()
            except Exception as exc:  # noqa: BLE001 - an unreadable configuration means no narrative
                return None, f"gateway configuration could not be read: {type(exc).__name__}"
            if "text" not in cfg.models:
                return None, "no model configured for role 'text' (EDP_LLM_MODEL_TEXT)"
            if not cfg.api_key:
                return None, "OPENAI_API_KEY is not set"
            self._gateway = Gateway(cfg)
        if "text" not in self._gateway.config.models:
            return None, "no model configured for role 'text' (EDP_LLM_MODEL_TEXT)"
        return self._gateway, None

    @property
    def store(self) -> ArtifactStore:
        if self._store is None:
            from edp_fabric import FabricStore  # entry-point loading: local Fabric (ADR-0008)

            data_dir = os.environ.get("EDP_DATA_DIR")
            if not data_dir:
                raise RuntimeError(
                    "InsightReport needs a store, or EDP_DATA_DIR set to the local data folder"
                )
            self._store = FabricStore(Path(data_dir) / "fabric")
        return self._store

    def run(self, req: BlockRequest) -> BlockResult:
        required = req.model_copy(update={"inputs": [a for a in req.inputs if a.kind not in OPTIONAL_INPUTS]})
        reason = skip_reason(required)
        if reason:
            return pass_through(self.name, self.produces, req, reason)
        by_kind = {a.kind: a for a in req.inputs}
        missing = sorted({"margins", "solver_runs", "design_graph"} - set(by_kind))
        if missing:
            return self._blocked(req, "MISSING_INPUT", f"report needs {', '.join(missing)}")
        docs: dict[str, Any] = {
            kind: json.loads(self.store.read(by_kind[kind].uri))
            for kind in ("margins", "solver_runs", "design_graph")
        }
        if "geometry" in by_kind:
            docs["title_block"] = (
                json.loads(self.store.read(by_kind["geometry"].uri)).get("title_block") or {}
            )
        try:
            docs["run_params"] = {"overrides": overrides(req)}  # cited by the report (edp_kit.overrides)
        except OverrideError as exc:
            return self._blocked(req, "BAD_OVERRIDE", str(exc))
        absent = envelope.NOT_BUILT
        env_art = by_kind.get("envelope")
        if env_art is not None and is_placeholder(env_art):
            absent = envelope.SKIPPED if env_art.uri.startswith("skipped://") else envelope.NOT_BUILT
        elif env_art is not None:
            try:
                docs.update(envelope.run_store_documents(json.loads(self.store.read(env_art.uri))))
            except (ValueError, ValidationError) as exc:
                return self._blocked(req, "BAD_ENVELOPE", f"the envelope is not an Envelopes record: {exc}")
        runs = docs["solver_runs"]
        for name, recorded in (
            ("load_cases", runs["load_cases_sha256"]),
            ("materials", runs["materials_sha256"]),
        ):
            path = _packs_root() / runs["domain_pack"] / f"{name}.json"
            raw = path.read_bytes() if path.is_file() else b""
            if hashlib.sha256(raw).hexdigest() != recorded:
                return self._blocked(
                    req,
                    "PACK_CHANGED",
                    f"{path.name} differs from the file the solver used (hash {recorded[:12]})",
                )
            docs[name] = json.loads(raw)
        store = RunStore(docs)
        composed = compose_parts(req.run_id, store, absent)
        identifiers, summary = composed.identifiers, composed.summary
        told = self._narrate(req, composed)
        report = told.report
        problems = check(report, store, identifiers)
        report_uri = self.store.write(req.run_id, self.name, "report.json", report.model_dump_json().encode())
        bad_claims = {p.split(":", 1)[0] for p in problems}
        metrics: dict[str, Any] = {
            "claims": len(report.claims),
            "claims_verified": sum(1 for c in report.claims if c.id not in bad_claims),
            "fact_check_problems": problems,
            "governing": summary["governing"],
            "narrative": told.narrative,
            "model_calls": told.model_calls,
        }
        if told.judge is not None:
            metrics["judge"] = told.judge
        outputs = [
            Artifact(
                kind="report",
                uri=report_uri,
                schema_version=SCHEMA_VERSION,
                sources=by_kind["margins"].sources,
            )
        ]
        if problems:
            # Blocking (AC-P6-03): the run stops here; a reviewer cannot approve past a failed check.
            flags = [Flag(code="FACT_CHECK_FAILED", message=p, severity="block") for p in problems]
            flags += told.flags
            return BlockResult(
                run_id=req.run_id, status="failed", outputs=outputs, flags=flags, metrics=metrics
            )
        meta = {
            **summary,
            "domain_pack": runs["domain_pack"],
            "materials_sha256": runs["materials_sha256"],
            "load_cases_sha256": runs["load_cases_sha256"],
        }
        docx_uri = self.store.write(req.run_id, self.name, "report.docx", to_docx(report, meta))
        outputs.append(
            Artifact(kind="docx", uri=docx_uri, schema_version="file", sources=by_kind["margins"].sources)
        )
        metrics["docx_uri"] = docx_uri
        pdf_uri = self.store.write(req.run_id, self.name, "report.pdf", to_pdf(report, meta))
        outputs.append(
            Artifact(kind="pdf", uri=pdf_uri, schema_version="file", sources=by_kind["margins"].sources)
        )
        metrics["pdf_uri"] = pdf_uri
        # What the signed copy is rendered from, beside report.json (edp_b8_report.signed; OD-77).
        metrics["document_meta"] = meta
        flags = [
            Flag(
                code="SIGN_OFF_REQUIRED",
                message="the report is a draft until an engineer approves it",
                severity="review",
            ),
            *told.flags,
        ]
        return BlockResult(
            run_id=req.run_id, status="needs_review", outputs=outputs, flags=flags, metrics=metrics
        )

    def render_signed(
        self, report_json: bytes, meta: dict[str, Any], reviewer: str, date: str
    ) -> tuple[bytes, bytes, str]:
        """(DOCX, PDF, status line) of the signed copy of a report this block wrote
        (``edp_b8_report.signed``). Called by the orchestrator once, when a person approves the
        sign-off stop (``edp_orchestrator.signoff``; OD-77)."""
        docx, pdf = render_signed(Report.model_validate_json(report_json), meta, reviewer, date)
        lead, rest = signed_status(" ".join(reviewer.split()), date)
        return docx, pdf, lead + rest

    def _narrate(self, req: BlockRequest, composed: Composed) -> narrative.Outcome:
        """The report with narrated sections, or the template report and the reason it was kept.

        Run parameters: ``narrative`` (false keeps the template), ``narrative_sections`` (default
        ``["summary"]``), ``data_class`` (default ``client``, OD-39)."""
        report = composed.report
        if req.params.get("narrative", True) is False:
            return narrative.fallback(report, "turned off for this run (narrative: false)")
        keys, bad = narrative.sections_param(req.params)
        if bad:
            return narrative.fallback(report, bad)
        gateway, reason = self.gateway()
        if gateway is None:
            return narrative.fallback(report, reason or "no gateway")
        return narrative.write(
            gateway,
            report,
            composed.templates,
            composed.identifiers,
            keys,
            narrative.data_class_param(req.params),
            req.run_id,
        )

    def _blocked(self, req: BlockRequest, code: str, message: str) -> BlockResult:
        return BlockResult(
            run_id=req.run_id,
            status="failed",
            outputs=[],
            flags=[Flag(code=code, message=message, severity="block")],
        )
