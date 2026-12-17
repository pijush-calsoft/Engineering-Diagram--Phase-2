"""Local console API (plan Phase 1 console shell, §4.3 "FastAPI SSE ... carrying LangGraph events").

One process serves the console and fronts the Data Fabric, Data Catalogue and
orchestrator, using the local adapters (ADR-0008). Blocks registered through the
``edp.blocks`` entry point replace the stubs; the rest stay stubs.

The chat panel asks the Data Catalogue for cited answers about a run, through the Model
Gateway (ADR-0009). Sample drawings are synthetic data; uploads are treated as client data
(OD-39): their text is redacted like any other, and their images would be refused.

Audit trail (plan Phase 6 Audit task 1): ``/api/runs/{id}/lineage`` (JSON), ``lineage.jsonl`` and
``openlineage.json`` export a run's element-level lineage (``edp_catalogue.lineage``). The review
queue (``/api/review-queue``) lists runs waiting for a reviewer; ``/api/runs/{id}/resume`` continues
a run that stopped mid-block, for example when the server was restarted during a run.

Signed copies (deck slide 77, OD-77; ``edp_orchestrator.signoff``): approving block 8's sign-off
writes the locked signed DOCX and PDF and their manifest once. ``/api/runs/{id}/signed`` returns the
manifest, ``/signed/verify`` recomputes its hashes, ``/signed.docx`` and ``/signed.pdf`` serve the
copies only while they match it; all four answer 404 before sign-off.

Floor plans (OD-79): ``/api/designs/chat`` turns a person's words into a design brief through the Model
Gateway (``edp_floorplan.chat``) and starts a floor-plan run on its own pipeline (block ``fp_design``),
checkpointed in ``checkpoints_floorplan.sqlite``. Naming a floor-plan run changes that design: the brief is
edited and laid out again as a new run, so the earlier plan stays as it was. ``/api/runs/{id}/design``
returns the design conversation that led to a plan, ``/plan.dxf`` its drawing and ``/model`` its 3D model.

Usage: ``uv run python -m edp_orchestrator.server --data-dir var [--port 8765] [--golden DIR ...]``
"""

import argparse
import hashlib
import ipaddress
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.types import ASGIApp, Receive, Scope, Send

from edp_b1_parser.mesh import Mesh, mesh_of
from edp_catalogue import Catalogue
from edp_catalogue.answer import CitedAnswer, Turn, cited_answer, facts_from_run
from edp_catalogue.lineage import lineage_records, openlineage_events, to_jsonl
from edp_contracts import Artifact, Block, Flag, SourceLocator
from edp_contracts.artifacts.design_graph import DesignGraph
from edp_contracts.artifacts.design_intent import DesignIntent
from edp_contracts.artifacts.design_proposals import DesignProposals, Disposition, Origin
from edp_contracts.artifacts.floor_plan import SCHEMA_VERSION as PLAN_SCHEMA_VERSION
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief
from edp_contracts.artifacts.geometry import Geometry
from edp_contracts.registry import discover_blocks
from edp_fabric import FabricStore, IngestResult, UnsupportedTypeError
from edp_floorplan import LayoutError, PackError, design_turn, load_layout, write_dxf
from edp_floorplan import Turn as DesignTurn
from edp_floorplan import layout as lay_out
from edp_floorplan.chat import model_proposer
from edp_floorplan.proposals import (
    EditError,
    assess,
    dispose,
    dispose_plan,
    measure,
    proposal,
    propose_and_dispose,
    settled,
    stated_keys,
)
from edp_floorplan.proposals import diff as brief_diff
from edp_gateway import DataClass, Gateway, GatewayConfig, GatewayError
from edp_kit import (
    CorrectionError,
    InMemoryEventBus,
    OverrideError,
    apply_corrections,
    apply_feature_edits,
    check_corrections_kept,
    parse_corrections,
    parse_feature_edits,
    parse_overrides,
)
from edp_orchestrator.audit import run_lineage
from edp_orchestrator.graph import Orchestrator, RunStatus
from edp_orchestrator.signoff import SIGNED_MANIFEST, SignedRecord, SignOff, SignOffError, Verification
from edp_orchestrator.stubs import stub_blocks

log = logging.getLogger(__name__)

CONSOLE_DIST = Path(__file__).resolve().parents[3] / "console" / "dist"


class ConsoleFiles(StaticFiles):
    """The built console. Its page is checked with the server on every load, so a rebuilt console is seen
    at once; the hashed scripts and styles it names can be cached."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache"
        return response


POLL_SECONDS = 0.2
SAMPLE_SUFFIXES = {".dxf", ".dwg", ".pdf", ".step", ".stp", ".igs", ".iges", ".stl"}
SAMPLE_SUFFIXES |= {".png", ".jpg", ".jpeg", ".tif", ".tiff"}  # scans (ADR-0007)
CONSTRUCTION_SAMPLE_PREFIX = "con-"  # samples from edp_eval.synth.construction run with that domain pack
FLOOR_PLAN = "floor_plan"  # the floor-plan pipeline (OD-79)
FLOOR_PLAN_PACK = "residential"
PLAN_BLOCKS = ("fp_design", "fp_checks", "fp_structure", "fp_space", "fp_verify", "fp_report")
FLOOR_PLAN_READ = "floor_plan_read"  # a floor-plan drawing read into a plan (phase C, OD-82)
READING_BLOCK = "b2_interpretation"  # stops for the reading review when a run asks (edp_kit.readings)
READ_BLOCKS = ("fp_read", "fp_checks", "fp_structure", "fp_space", "fp_verify", "fp_report")
FLOOR_PLAN_SAMPLE_PREFIX = "fp-"  # samples from edp_eval.synth.floorplans: the reading pipeline
# The layout's own check of a brief in the chat, before any run: its locators are never stored.
CHECK_SOURCE = SourceLocator(file_id="design-chat-check", version="none", confidence=1.0)


class StartedRun(BaseModel):
    run_id: str
    upload: IngestResult


class ReviewDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reviewer: str
    # The block whose review stop the reviewer saw. The console sends it; when it is left out, the
    # block stopped when the request arrives is used. A decision for an earlier stop is refused.
    block: str | None = None
    # Reading review (edp_kit.readings): parameter id -> corrected value, in the drawing's units.
    # Only with an approval of block 2's READING_REVIEW stop.
    corrections: dict[str, float] = {}
    # Reading review: features added, removed or changed (edp_kit.readings.parse_feature_edits).
    features: list[dict] = []


class BlockInfo(BaseModel):
    name: str
    version: str
    real: bool
    pipeline: str = "drawing"  # "drawing" (blocks 1 to 8) or "floor_plan"


class DesignInfo(BaseModel):
    """One turn of the design chat that produced a floor-plan run."""

    title: str
    request: str  # the person's words
    reply: str
    changes: list[str] = []
    assumptions: list[str] = []
    brief_uri: str
    # Stage D7 (OD-90): how the change came about, and what the engine made of it.
    source: str = "chat"  # chat (the model wrote the brief) or proposal (the person accepted edits)
    edits: list[str] = []
    reviewer: str | None = None
    decision: str | None = None  # the engine's: approved, referred or rejected
    engine_reasons: list[str] = []


class ProposeRequest(BaseModel):
    locked: list[str] = []  # brief keys the person fixed
    set_aside: list[str] = []  # proposal ids the person set aside
    chosen: list[str] = []  # edits the person has taken so far
    person: list[list[str]] = []  # the person's own proposals, each a list of edits
    ask_model: bool = False  # the model proposes too (needs the Model Gateway)
    depth: int = Field(2, ge=0, le=3)  # foresight: how many edits ahead (0 or 1: none)


class AcceptRequest(BaseModel):
    edits: list[str] = Field(min_length=1)
    locked: list[str] = []
    reviewer: str = Field(min_length=1)
    title: str | None = None


class AcceptReply(BaseModel):
    run_id: str
    disposition: Disposition


class SceneEdit(BaseModel):
    """A plan edited in 3D (stage D9, OD-92): Pascal Editor's scene graph as it saves it."""

    scene: dict
    locked: list[str] = []  # brief keys the person fixed (D7): an edit that changes one is rejected
    reviewer: str | None = None  # who accepts it (needed to accept)
    title: str | None = None


class SceneReply(BaseModel):
    disposition: Disposition
    flags: list[Flag] = []  # what reading the scene back found
    added: list[str] = []  # plan ids of what the person added in 3D
    removed: list[str] = []  # plan ids of what they took away
    run_id: str | None = None  # the change run, once accepted


class DesignChat(BaseModel):
    message: str
    run_id: str | None = None  # the floor-plan run to change; none starts a new design
    history: list[DesignTurn] = []


class DesignChatReply(BaseModel):
    reply: str
    run_id: str | None = None  # the new run, when the turn produced a brief
    changes: list[str] = []
    questions: list[str] = []
    assumptions: list[str] = []
    problems: list[str] = []  # why the layout refused the design, when nothing ran
    cost_usd: float = 0.0
    engine: Disposition | None = None  # the engine's disposition of a change (stage D7)


class ChatStatus(BaseModel):
    available: bool
    reason: str | None = None
    model: str | None = None


class ChatQuestion(BaseModel):
    question: str
    history: list[Turn] = []


class Spend(BaseModel):
    spent_usd: float
    calls: int


class RunSummary(BaseModel):
    run_id: str
    filename: str
    kind: str
    data_class: str
    state: str
    running: bool
    started: float
    parent: str | None = None
    overrides: dict[str, float] = {}


class RunView(BaseModel):
    status: RunStatus
    running: bool
    upload: IngestResult | None
    design: DesignInfo | None = None
    pipeline: str = "drawing"
    artifacts: list[dict]
    domain_pack: str | None = None
    parent: str | None = None
    overrides: dict[str, float] = {}


class Rerun(BaseModel):
    overrides: dict[str, float]


class QueueFlag(BaseModel):
    code: str
    message: str
    severity: str


class QueueItem(BaseModel):
    """A run waiting for a reviewer (plan Phase 6 "review queue for flags"; AC-P6-07)."""

    run_id: str
    filename: str
    block: str
    flags: list[QueueFlag]
    started: float
    parent: str | None = None
    overrides: dict[str, float] = {}


class RunRecord(BaseModel):
    """What the console knows about a run beyond its checkpoint, kept in ``console_runs.jsonl`` so
    runs survive a restart. Block results and the review stop are in the orchestrator's checkpoint."""

    run_id: str
    upload: IngestResult | None = None  # a drawing run
    design: DesignInfo | None = None  # a floor-plan run from the design chat
    data_class: DataClass
    params: dict
    started: float
    parent: str | None = None


class Console:
    def __init__(
        self, data_dir: Path, golden: Path | list[Path] | None = None, gateway: Gateway | None = None
    ) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["EDP_DATA_DIR"] = str(data_dir)  # entry-point blocks share this Fabric
        self.bus = InMemoryEventBus()
        self.fabric = FabricStore(data_dir / "fabric", self.bus)
        self.catalogue = Catalogue(data_dir / "catalogue.sqlite", self.bus)
        real = discover_blocks()
        self.blocks: list[Block] = [real.get(b.name, b) for b in stub_blocks()]
        self.real = set(real)
        self.signoff = SignOff(self.fabric, self.catalogue)
        self.orchestrator = Orchestrator(
            self.blocks, self.catalogue, self.bus, data_dir / "checkpoints.sqlite", signer=self.signoff
        )
        # The floor-plan pipeline (OD-79), when its block is installed.
        # fp_design lays the plan out; the checks and the report follow when installed (phase B, OD-79).
        self.plan_blocks: list[Block] = (
            [real[n] for n in PLAN_BLOCKS if n in real] if "fp_design" in real else []
        )
        self.plans: Orchestrator | None = (
            Orchestrator(
                self.plan_blocks,
                self.catalogue,
                self.bus,
                data_dir / "checkpoints_floorplan.sqlite",
                signer=self.signoff,
            )
            if self.plan_blocks
            else None
        )
        self.designs: dict[str, DesignInfo] = {}
        # Reading floor-plan drawings (phase C): the same checks and report after fp_read.
        self.read_blocks: list[Block] = (
            [real[n] for n in READ_BLOCKS if n in real] if "fp_read" in real else []
        )
        self.reads: Orchestrator | None = (
            Orchestrator(
                self.read_blocks,
                self.catalogue,
                self.bus,
                data_dir / "checkpoints_floorplan_read.sqlite",
                signer=self.signoff,
            )
            if self.read_blocks
            else None
        )
        self.golden = [golden] if isinstance(golden, Path) else list(golden or [])
        self.lock = threading.Lock()  # one pipeline run at a time (the load test measures the queue)
        # Guards writes that request threads make side by side: Fabric ingest of the same file lands on the
        # same commit folder, and appends to console_runs.jsonl lost lines at 50 concurrent requests.
        self.write_lock = threading.Lock()
        self.running: set[str] = set()
        self.uploads: dict[str, IngestResult] = {}
        self.data_class: dict[str, DataClass] = {}
        self.started: dict[str, float] = {}
        self.params: dict[str, dict] = {}
        self.parent: dict[str, str] = {}
        self.meshes: dict[str, Mesh] = {}
        self._gateway = gateway
        self.records = data_dir / "console_runs.jsonl"
        self.skipped_records: list[int] = []  # line numbers of console_runs.jsonl that did not parse
        self._load_records()

    def _load_records(self) -> None:
        """Runs from earlier sessions on this data folder. A run that was mid-block when the
        server stopped shows as stopped (its checkpoint keeps every completed block).

        A line that does not parse (cut short when the server was killed or the disk filled during an
        append, or written by an older version) is skipped and logged, so the server still starts on the
        folder; the runs on the other lines stay listed."""
        if not self.records.is_file():
            return
        for number, line in enumerate(self.records.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                rec = RunRecord.model_validate_json(line)
            except ValueError as exc:  # pydantic ValidationError is a ValueError
                self.skipped_records.append(number)
                log.warning("%s line %d skipped: not a run record (%s)", self.records.name, number, exc)
                continue
            self._remember(rec)

    def _remember(self, rec: RunRecord) -> None:
        if rec.upload is not None:
            self.uploads[rec.run_id] = rec.upload
        if rec.design is not None:
            self.designs[rec.run_id] = rec.design
        self.data_class[rec.run_id] = rec.data_class
        self.params[rec.run_id] = rec.params
        self.started[rec.run_id] = rec.started
        if rec.parent:
            self.parent[rec.run_id] = rec.parent

    def known(self, run_id: str) -> bool:
        return run_id in self.uploads or run_id in self.designs

    def orch(self, run_id: str) -> Orchestrator:
        """The pipeline a run belongs to: floor-plan runs have their own (OD-79)."""
        if run_id in self.designs and self.plans is not None:
            return self.plans
        if self.is_read(run_id) and self.reads is not None:
            return self.reads
        return self.orchestrator

    def is_read(self, run_id: str) -> bool:
        """A floor-plan drawing read into a plan (phase C)."""
        return self.params.get(run_id, {}).get("pipeline") == FLOOR_PLAN_READ

    def gateway(self) -> Gateway:
        """The Model Gateway, created on first use from ``.env`` (it needs ``OPENAI_API_KEY``)."""
        if self._gateway is None:
            self._gateway = Gateway(GatewayConfig.load())
        return self._gateway

    def chat_status(self) -> ChatStatus:
        try:
            cfg = self.gateway().config
        except Exception as exc:  # noqa: BLE001 - any configuration problem disables chat
            return ChatStatus(available=False, reason=f"Model Gateway not configured: {type(exc).__name__}")
        if not cfg.api_key:
            return ChatStatus(available=False, reason="Set OPENAI_API_KEY in .env to ask questions")
        if "text" not in cfg.models:
            return ChatStatus(available=False, reason="Set EDP_LLM_MODEL_TEXT in .env to ask questions")
        return ChatStatus(available=True, model=cfg.models["text"])

    def artifact_json(self, run_id: str, kind: str) -> dict | None:
        for r in self.catalogue.by_run(run_id):
            if r.artifact.kind == kind and r.artifact.uri.startswith("fabric://"):
                return json.loads(self.fabric.read(r.artifact.uri))
        return None

    def ask(self, run_id: str, q: ChatQuestion) -> CitedAnswer:
        status = self.orch(run_id).status(run_id)
        flags = [f for r in status.results for f in r.get("flags", [])]
        facts = facts_from_run(
            self.artifact_json(run_id, "geometry"),
            self.artifact_json(run_id, "design_graph"),
            self.artifact_json(run_id, "similar_parts"),
            flags,
        )
        return cited_answer(
            self.gateway(), q.question, facts, self.data_class.get(run_id, "client"), run_id, q.history
        )

    def runs(self) -> list[RunSummary]:
        """Runs started on this data folder, newest first (kept across restarts)."""
        out = []
        named = [
            (r, u.filename, FLOOR_PLAN if self.is_read(r) else str(u.kind)) for r, u in self.uploads.items()
        ]
        named += [(r, d.title, FLOOR_PLAN) for r, d in self.designs.items()]
        for run_id, filename, kind in named:
            out.append(
                RunSummary(
                    run_id=run_id,
                    filename=filename,
                    kind=kind,
                    data_class=self.data_class.get(run_id, "client"),
                    state=self.orch(run_id).status(run_id).state,
                    running=run_id in self.running,
                    started=self.started.get(run_id, 0.0),
                    parent=self.parent.get(run_id),
                    overrides=self.params.get(run_id, {}).get("overrides", {}),
                )
            )
        return sorted(out, key=lambda r: r.started, reverse=True)

    def mesh(self, run_id: str) -> Mesh:
        """Triangles of the run's 3D input, for the viewer (display only; cached per run)."""
        if run_id not in self.meshes:
            up = self.uploads[run_id]
            self.meshes[run_id] = mesh_of(self.fabric.read(up.uri), up.kind)
        return self.meshes[run_id]

    def block_output(self, run_id: str, block: str, kind: str) -> bytes | None:
        """The bytes of a block's stored output, or None when the block has not written one."""
        for r in self.catalogue.by_run(run_id):
            if r.block == block and r.artifact.kind == kind and r.artifact.uri.startswith("fabric://"):
                return self.fabric.read(r.artifact.uri)
        return None

    def report_file(self, run_id: str, kind: Literal["docx", "pdf"]) -> bytes | None:
        """The draft report of a run: block 8's for a drawing, ``fp_report``'s for a floor plan."""
        if run_id in self.designs or self.is_read(run_id):
            return self.block_output(run_id, "fp_report", kind)
        if run_id in self.uploads:
            return self.block_output(run_id, "b8_report", kind)
        return None

    def model_mesh(self, run_id: str) -> Mesh:
        """Triangles of the model block 5 generated, or of a floor plan, for the viewer (cached per run)."""
        key = f"{run_id}#model"
        if key not in self.meshes and (run_id in self.designs or self.is_read(run_id)):
            block = "fp_read" if self.is_read(run_id) else "fp_design"
            data = self.block_output(run_id, block, "plan_model")
            if data is None:
                raise LookupError(f"run {run_id} has no plan model yet")
            self.meshes[key] = Mesh.model_validate_json(data)
        if key not in self.meshes:
            step = self.block_output(run_id, "b5_opencad", "step")
            if step is None:
                raise LookupError(f"run {run_id} has no generated model yet")
            self.meshes[key] = mesh_of(step, "step")
        return self.meshes[key]

    def start(
        self,
        filename: str,
        data: bytes,
        data_class: DataClass = "client",
        domain_pack: str | None = None,
        pipeline: str | None = None,
        review_readings: bool = False,
    ) -> StartedRun:
        if pipeline == FLOOR_PLAN_READ and self.reads is None:
            raise LookupError("the floor-plan reader (edp-floorplan) is not installed")
        with self.write_lock:
            upload = self.fabric.ingest(filename, data, uploader="console")
        if pipeline == FLOOR_PLAN_READ and upload.kind not in ("dxf", "pascal_scene", "ifc"):
            raise UnsupportedTypeError(
                "floor plans are read from DXF drawings, Pascal scenes and IFC files (PDF and scans: OD-82)"
            )
        # Blocks 4 to 8 run only for a run that names its domain pack (edp_kit.passthrough).
        params: dict = {"data_class": data_class}
        if domain_pack:
            params["domain_pack"] = domain_pack
        if pipeline == FLOOR_PLAN_READ:
            params["pipeline"] = FLOOR_PLAN_READ
            params["domain_pack"] = domain_pack or FLOOR_PLAN_PACK
        elif review_readings:
            params["review_readings"] = True  # block 2 stops for the reading review (edp_kit.readings)
        return self._launch(upload, params)

    def rerun(self, run_id: str, changes: dict[str, float]) -> StartedRun:
        """The same drawing again with a person's changes (edp_kit.overrides); a new run, so the
        first one and its report stay as they were."""
        if run_id in self.designs:
            raise OverrideError("a floor plan is changed through the design chat")
        if self.is_read(run_id):
            raise OverrideError("a plan read from a drawing is changed on the drawing")
        if run_id not in self.uploads:
            raise KeyError(run_id)
        params = dict(self.params[run_id])
        if not params.get("domain_pack"):
            raise OverrideError("changes need a run with a domain pack (blocks 4 to 8)")
        params["overrides"] = parse_overrides(changes)
        # The readings were reviewed on the first run: block 2 applies the same corrections and
        # does not ask again (edp_kit.readings).
        params.pop("review_readings", None)
        carried = self.corrections(run_id)
        if carried:
            params["corrections"] = carried
        else:
            params.pop("corrections", None)
        edits = self.feature_edits(run_id)
        if edits:
            params["feature_edits"] = edits
        else:
            params.pop("feature_edits", None)
        return self._launch(self.uploads[run_id], params, parent=run_id)

    def _launch(self, upload: IngestResult, params: dict, parent: str | None = None) -> StartedRun:
        run_id = f"run-{uuid.uuid4().hex[:8]}"
        rec = RunRecord(
            run_id=run_id,
            upload=upload,
            data_class=params["data_class"],
            params=params,
            started=time.time(),
            parent=parent,
        )
        self._record(rec)
        self.running.add(run_id)
        threading.Thread(
            target=self._work,
            args=(run_id, lambda: self.orch(run_id).start(run_id, [upload.as_artifact()], params)),
            daemon=True,
        ).start()
        return StartedRun(run_id=run_id, upload=upload)

    def design_chat(self, q: DesignChat) -> DesignChatReply:
        """One design-chat turn (OD-79): the model writes or edits the brief, the layout checks it, and a
        brief that fits starts a floor-plan run. ``q.run_id`` names the plan being changed."""
        if self.plans is None:
            raise LookupError("the floor-plan block (edp-floorplan) is not installed")
        current = None
        if q.run_id is not None:
            info = self.designs.get(q.run_id)
            if info is None:
                raise KeyError(q.run_id)
            current = PlanBrief.model_validate_json(self.fabric.read(info.brief_uri))
        pack = load_layout(FLOOR_PLAN_PACK)

        def check(brief: PlanBrief) -> list[str]:
            try:
                lay_out(brief, pack, CHECK_SOURCE)
            except LayoutError as exc:
                return exc.reasons
            except PackError as exc:
                return [str(exc)]
            return []

        outcome = design_turn(self.gateway(), q.message, current, q.history, "client", check, run_id=q.run_id)
        reply = DesignChatReply(
            reply=outcome.reply,
            changes=outcome.changes,
            questions=outcome.questions,
            problems=outcome.problems,
            cost_usd=round(outcome.cost_usd, 6),
        )
        if outcome.brief is None:
            return reply
        brief = outcome.brief
        engine = None
        if current is not None:
            # The model proposed this brief; the engine disposes of it as a change the person asked for
            # (held to R1 to R4) and says what it does to the whole design (stage D7, OD-90).
            ctx = self.design_context(q.run_id) if q.run_id else None
            base = assess(current, FLOOR_PLAN_PACK, origin=ctx["origin_intent"] if ctx else None)
            engine = dispose(
                proposal("model", brief_diff(current, brief), title=q.message[:80]),
                base,
                previous=ctx["previous"] if ctx else None,
                pack=FLOOR_PLAN_PACK,
                requested=True,
                origin=ctx["origin_intent"] if ctx else None,
            )
            if engine.decision == "rejected":
                return reply.model_copy(
                    update={"engine": engine, "problems": engine.reasons, "reply": outcome.reply
                            + " The engine refused the change: " + "; ".join(engine.reasons)}
                )  # fmt: skip
        info = DesignInfo(
            title=brief.name,
            request=q.message,
            reply=outcome.reply,
            changes=outcome.changes,
            assumptions=brief.assumptions,
            brief_uri="",
            edits=engine.proposal.edits if engine else [],
            decision=engine.decision if engine else None,
            engine_reasons=engine.reasons if engine else [],
        )
        run_id = self._start_design(brief, info, q.run_id)
        return reply.model_copy(update={"run_id": run_id, "assumptions": brief.assumptions, "engine": engine})

    def _start_design(self, brief: PlanBrief, info: DesignInfo, parent: str | None) -> str:
        """Start a floor-plan run for ``brief``. A change (``parent``) is checked against what the earlier
        plan meant to keep (stage D4, OD-87)."""
        assert self.plans is not None
        run_id = f"run-{uuid.uuid4().hex[:8]}"
        data = brief.model_dump_json(indent=2).encode()
        with self.write_lock:
            uri = self.fabric.write(run_id, "design_chat", "brief.json", data)
        commit = uri[len("fabric://") :].split("/")[2]
        source = SourceLocator(
            file_id=hashlib.sha256(data).hexdigest(), version=commit, handle="brief", confidence=1.0
        )
        art = Artifact(kind="floor_plan_brief", uri=uri, schema_version=PLAN_SCHEMA_VERSION, sources=[source])
        info = info.model_copy(update={"brief_uri": uri})
        # Text a person types is treated like an upload: client data (OD-39).
        params = {"data_class": "client", "domain_pack": FLOOR_PLAN_PACK, "pipeline": FLOOR_PLAN}
        if parent is not None:
            earlier = [
                r.artifact.uri for r in self.catalogue.by_run(parent) if r.artifact.kind == "design_intent"
            ]
            if earlier:
                params["previous_intent"] = earlier[-1]
        rec = RunRecord(
            run_id=run_id,
            design=info,
            data_class="client",
            params=params,
            started=time.time(),
            parent=parent,
        )
        self._record(rec)
        self.running.add(run_id)
        plans = self.plans
        threading.Thread(
            target=self._work, args=(run_id, lambda: plans.start(run_id, [art], params)), daemon=True
        ).start()
        return run_id

    # -- stage D7 (OD-90): AI proposes, the engine disposes ---------------------------------------------

    def _intent_of(self, run_id: str) -> DesignIntent | None:
        uris = [r.artifact.uri for r in self.catalogue.by_run(run_id) if r.artifact.kind == "design_intent"]
        return DesignIntent.model_validate_json(self.fabric.read(uris[-1])) if uris else None

    def design_context(self, run_id: str) -> dict:
        """A designed run's brief, what it means to keep, and the project's start: the first run of its
        line, the person's words then, the values they stated and what that first plan meant to keep."""
        info = self.designs[run_id]
        chain: list[str] = []
        cur: str | None = run_id
        while cur is not None and cur in self.designs and cur not in chain:
            chain.append(cur)
            cur = self.parent.get(cur)
        first = chain[-1]
        first_info = self.designs[first]
        first_brief = PlanBrief.model_validate_json(self.fabric.read(first_info.brief_uri))
        origin_intent = self._intent_of(first)
        stated = sorted(stated_keys(first_brief))
        return {
            "brief": PlanBrief.model_validate_json(self.fabric.read(info.brief_uri)),
            "previous": self._intent_of(run_id),
            "origin_intent": origin_intent,
            "stated": stated,
            "origin": Origin(
                run_id=first,
                request=first_info.request,
                intents=len(origin_intent.intents) if origin_intent else 0,
                brief_sha256=hashlib.sha256(first_brief.model_dump_json().encode()).hexdigest(),
                stated=stated,
            ),
        }

    def propose(self, run_id: str, q: ProposeRequest) -> tuple[DesignProposals, float]:
        """The engine's proposals for a designed run (and the person's, and the model's when asked), each
        validated, verified on the whole design and disposed of."""
        ctx = self.design_context(run_id)
        spent: list[float] = []
        model = model_proposer(self.gateway(), "client", run_id, spent) if q.ask_model else None
        person = [proposal("person", edits) for edits in q.person if edits]
        result = propose_and_dispose(
            run_id,
            ctx["brief"],
            FLOOR_PLAN_PACK,
            previous=ctx["previous"],
            locked=q.locked,
            set_aside=q.set_aside,
            chosen=q.chosen,
            proposals=person,
            origin=ctx["origin_intent"],
            depth=q.depth,
            stated=ctx["stated"],
            model=model,
            origin_request=ctx["origin"].request,
        )
        result.origin = ctx["origin"]
        return result, sum(spent)

    def accept(self, run_id: str, q: AcceptRequest) -> AcceptReply:
        """The person accepts edits: the engine disposes of them once more as the person's own change
        (held to R1 to R4), and a run that fits starts as a change to ``run_id``. ``EditError`` when the
        engine rejects them."""
        ctx = self.design_context(run_id)
        p = proposal("person", q.edits, title=q.title or "")
        base = assess(ctx["brief"], FLOOR_PLAN_PACK, origin=ctx["origin_intent"])
        d = dispose(p, base, q.locked, ctx["previous"], FLOOR_PLAN_PACK, requested=True,
                    origin=ctx["origin_intent"], stated=ctx["stated"])  # fmt: skip
        if d.decision == "rejected" or d.brief is None:
            raise EditError("; ".join(d.reasons) or "the engine rejected the change")
        brief = settled(PlanBrief.model_validate(d.brief), q.edits)
        info = DesignInfo(
            title=brief.name,
            request=f"Accepted: {p.title}",
            reply="; ".join(d.reasons),
            changes=d.changes,
            assumptions=brief.assumptions,
            brief_uri="",
            source="proposal",
            edits=list(q.edits),
            reviewer=q.reviewer,
            decision=d.decision,
            engine_reasons=d.reasons,
        )
        new = self._start_design(brief, info, run_id)
        with self.write_lock:
            self.fabric.write(new, "fp_propose", "accepted.json", d.model_dump_json(indent=2).encode())
        return AcceptReply(run_id=new, disposition=d)

    # -- stage D9 (OD-92): editing in 3D, round trip ------------------------------------------------------

    def _artifact_uri(self, run_id: str, kind: str) -> str | None:
        uris = [
            r.artifact.uri
            for r in self.catalogue.by_run(run_id)
            if r.artifact.kind == kind and r.artifact.uri.startswith("fabric://")
        ]
        return uris[-1] if uris else None

    def run_scene(self, run_id: str) -> dict:
        """The run's plan as Pascal's editor loads it (its ``SceneGraph``): the scene Pascal prepared and
        checked in the 3D step (stairs shaped, openings cut). ``LookupError`` when the run has none."""
        uri = self._artifact_uri(run_id, "spatial_model")
        if uri is None:
            raise LookupError(f"run {run_id} has no 3D model yet (the 3D step has not run)")
        nodes = json.loads(self.fabric.read(uri)).get("scene") or []
        if not nodes:
            raise LookupError(f"run {run_id} was not modelled by Pascal (Node.js or pascal/ not built)")
        return {
            "nodes": {n["id"]: n for n in nodes},
            "rootNodeIds": [n["id"] for n in nodes if n.get("parentId") is None],
        }

    def _scene_base(
        self, run_id: str
    ) -> tuple[FloorPlan, Any, DesignIntent | None, DesignIntent | None, list[str]]:
        """What a 3D edit of ``run_id`` is judged against: its plan measured as it stands, what it means to
        keep, and (for a line of runs that began in the design chat) the first plan's intents and stated
        values."""
        uri = self._artifact_uri(run_id, "floor_plan")
        if uri is None:
            raise LookupError(f"run {run_id} has no floor plan")
        plan = FloorPlan.model_validate_json(self.fabric.read(uri))
        root: str | None = run_id
        seen: set[str] = set()
        while root is not None and root not in self.designs and root not in seen:
            seen.add(root)
            root = self.parent.get(root)
        origin, stated, brief = None, [], None
        if root is not None and root in self.designs:
            ctx = self.design_context(root)
            origin, stated = ctx["origin_intent"], ctx["stated"]
            if root == run_id:
                brief = ctx["brief"]
        base = measure(plan, [], brief, FLOOR_PLAN_PACK, origin=origin)
        return plan, base, self._intent_of(run_id), origin, stated

    def scene_check(self, run_id: str, q: SceneEdit) -> SceneReply:
        """Read an edited scene back into a plan and dispose of it as the person's own change (not started).
        ``SceneError`` when the scene cannot be read."""
        from edp_floorplan.pack import load_json
        from edp_floorplan.scene_read import read_scene

        plan, base, previous, origin, stated = self._scene_base(run_id)
        got = read_scene(q.scene, base=plan, reading=load_json(FLOOR_PLAN_PACK, "reading.json"))
        d, _ = dispose_plan(got.plan, got.flags, base, FLOOR_PLAN_PACK, previous=previous, origin=origin,
                            locked=q.locked, stated=stated, title=q.title or "")  # fmt: skip
        return SceneReply(disposition=d, flags=got.flags, added=got.added, removed=got.removed)

    def scene_accept(self, run_id: str, q: SceneEdit) -> SceneReply:
        """The person accepts a plan edited in 3D: disposed of once more and, unless rejected, a run starts as
        a change of ``run_id`` that reads the scene (pipeline ``floor_plan_read``) and checks it like any
        plan, against what the earlier plan meant to keep. ``EditError`` when the engine rejects it."""
        if not q.reviewer:
            raise EditError("a reviewer is needed to accept a change")
        reply = self.scene_check(run_id, q)
        d = reply.disposition
        if d.decision == "rejected":
            raise EditError("; ".join(d.reasons) or "the engine rejected the change")
        data = json.dumps(q.scene, sort_keys=True).encode()
        with self.write_lock:
            upload = self.fabric.ingest(f"{run_id}-edited-in-3d.json", data, uploader="console")
        params: dict = {
            "data_class": self.params.get(run_id, {}).get("data_class", "client"),
            "pipeline": FLOOR_PLAN_READ,
            "domain_pack": FLOOR_PLAN_PACK,
            "base_plan": self._artifact_uri(run_id, "floor_plan"),
            "edited_in_3d": {"reviewer": q.reviewer, "decision": d.decision, "changes": d.changes},
        }
        if (previous := self._artifact_uri(run_id, "design_intent")) is not None:
            params["previous_intent"] = previous
        started = self._launch(upload, params, parent=run_id)
        with self.write_lock:
            self.fabric.write(
                started.run_id, "fp_scene", "accepted.json", d.model_dump_json(indent=2).encode()
            )
        return reply.model_copy(update={"run_id": started.run_id})

    def plan_ifc(self, run_id: str) -> bytes:
        """The run as an IFC file (IFC4), written by Pascal's exporter from the run's scene."""
        from edp_floorplan import pascal

        scene = self.run_scene(run_id)
        started = self.started.get(run_id)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started or 0))
        got = pascal.shared().call(
            "ifc_export", nodes=list(scene["nodes"].values()), name=run_id, timestamp=stamp
        )
        if not got.get("ifc"):
            raise LookupError(f"Pascal could not export run {run_id}: {got.get('errors')}")
        return str(got["ifc"]).encode("utf-8")

    def design_history(self, run_id: str) -> list[DesignInfo]:
        """The design-chat turns that led to a floor-plan run, oldest first."""
        turns: list[DesignInfo] = []
        seen: set[str] = set()
        current: str | None = run_id
        while current is not None and current in self.designs and current not in seen:
            seen.add(current)
            turns.append(self.designs[current])
            current = self.parent.get(current)
        return list(reversed(turns))

    def _record(self, rec: RunRecord) -> None:
        with self.write_lock, self.records.open("a+b") as f:
            # A line cut short by an earlier crash has no newline: start on a new line so this record
            # does not join it (and is not skipped with it on the next start).
            torn = f.seek(0, os.SEEK_END) > 0 and f.seek(-1, os.SEEK_END) >= 0 and f.read(1) != b"\n"
            f.write((b"\n" if torn else b"") + (rec.model_dump_json() + "\n").encode("utf-8"))
        self._remember(rec)

    def review(self, run_id: str, decision: ReviewDecision, block: str | None = None) -> None:
        """Apply a decision to the review stop of ``block`` (default: ``decision.block``). Two decisions
        queued for one stop cannot reach the next one: the orchestrator refuses the second, so a
        second approval of block 6 never signs off block 8.

        Corrections (a reading review) are checked here, before anything runs: ``CorrectionError``."""
        stop = block or decision.block
        replace = None
        if (decision.corrections or decision.features) and decision.decision == "approve":
            replace = self._corrector(run_id, decision.corrections, decision.reviewer, decision.features)
        self.running.add(run_id)
        threading.Thread(
            target=self._work,
            args=(
                run_id,
                lambda: self.orch(run_id).review(
                    run_id, decision.decision, decision.reviewer, block=stop, replace=replace
                ),
            ),
            daemon=True,
        ).start()

    def _reading_graph(self, run_id: str) -> tuple[dict, DesignGraph]:
        """Block 2's design graph at a reading-review stop: its artifact entry and the graph."""
        orch = self.orch(run_id)
        values = orch.app.get_state(orch._config(run_id)).values or {}
        last = (values.get("results") or [{}])[-1]
        if last.get("block") != READING_BLOCK or not any(
            f.get("code") == "READING_REVIEW" for f in last.get("flags") or []
        ):
            raise CorrectionError("corrections are made at block 2's reading review only")
        graphs = [
            a
            for a in values.get("artifacts") or []
            if a["block"] == READING_BLOCK and a["artifact"]["kind"] == "design_graph"
        ]
        if len(graphs) != 1:
            raise CorrectionError("corrections need exactly one design graph in the run")
        entry = graphs[0]
        return entry, DesignGraph.model_validate_json(self.fabric.read(entry["artifact"]["uri"]))

    def _locators(self, run_id: str) -> dict[str, SourceLocator]:
        """The drawing's entities by handle (block 1's geometry), for features a reviewer adds."""
        raw = self.artifact_json(run_id, "geometry")
        if raw is None:
            return {}
        return {
            e.locator.handle: e.locator for e in Geometry.model_validate(raw).entities if e.locator.handle
        }

    def _corrector(
        self, run_id: str, raw: dict[str, float], reviewer: str, raw_features: list[dict] | None = None
    ) -> Callable[[str, list[dict]], tuple[list[dict], dict]] | None:
        """Check the corrections now; the returned callable writes the reviewed design graph."""
        entry, graph = self._reading_graph(run_id)
        changes = parse_corrections(graph, raw)
        locators = self._locators(run_id) if raw_features else {}
        edits = parse_feature_edits(graph, raw_features or None, set(locators))
        check_corrections_kept(graph, changes, edits)
        if not changes and not edits:
            return None
        nodes = {n.id: n for n in graph.nodes}

        def replace(stopped: str, _artifacts: list[dict]) -> tuple[list[dict], dict]:
            if stopped != READING_BLOCK:
                raise CorrectionError("corrections are made at block 2's reading review only")
            at = datetime.now(UTC).isoformat()
            reviewed = apply_corrections(graph, changes, reviewer, at)
            before = {n.id for n in reviewed.nodes}
            reviewed = apply_feature_edits(reviewed, edits, reviewer, at, locators)
            original = Artifact.model_validate(entry["artifact"])
            with self.write_lock:
                uri = self.fabric.write(
                    run_id, READING_BLOCK, "design_graph-0.reviewed.json", reviewed.model_dump_json().encode()
                )
            art = original.model_copy(update={"uri": uri})
            version = next((b.version for b in self.blocks if b.name == READING_BLOCK), "")
            added = {
                "block": READING_BLOCK,
                "catalogue_id": self.catalogue.register(run_id, READING_BLOCK, version, art),
                "artifact": art.model_dump(mode="json"),
                "supersedes": original.uri,
            }
            details = {
                "corrections": [
                    {
                        "id": k,
                        "from": nodes[k].attributes.get("value"),
                        "to": v,
                        "unit": nodes[k].attributes.get("unit"),
                    }
                    for k, v in changes.items()
                ],
                "reviewed_uri": uri,
            }
            if edits:
                # Kept as sent, so a re-run applies the same edits; ``result`` names what each made.
                made = iter(n.id for n in reviewed.nodes if n.id not in before and n.kind == "feature")
                details["features"] = [
                    {**e, "result": next(made) if e["action"] != "remove" else e["id"]} for e in edits
                ]
            return [added], details

        return replace

    def feature_edits(self, run_id: str) -> list[dict]:
        """Feature edits that hold for this run: carried from its parent, or made at its reading review."""
        out: list[dict] = list(self.params.get(run_id, {}).get("feature_edits") or [])
        for r in self.orch(run_id).status(run_id).reviews:
            for e in r.get("features") or []:
                edit = {k: v for k, v in e.items() if k != "result"}
                out.append({**edit, "by": r.get("reviewer", ""), "at": r.get("at", "")})
        return out

    def corrections(self, run_id: str) -> dict[str, dict]:
        """Corrections that hold for this run: carried from its parent, or made at its reading review."""
        out: dict[str, dict] = dict(self.params.get(run_id, {}).get("corrections") or {})
        for r in self.orch(run_id).status(run_id).reviews:
            for c in r.get("corrections") or []:
                out[c["id"]] = {"value": c["to"], "by": r.get("reviewer", ""), "at": r.get("at", "")}
        return out

    def resume(self, run_id: str) -> None:
        """Continue a run that stopped mid-block (an error, or a server restart) from its checkpoint."""
        self.running.add(run_id)
        threading.Thread(
            target=self._work, args=(run_id, lambda: self.orch(run_id).resume(run_id)), daemon=True
        ).start()

    def review_queue(self) -> list[QueueItem]:
        """Runs waiting for a reviewer, newest first, with the flags of the block that stopped."""
        out = []
        for summary in self.runs():
            if summary.state != "awaiting_review" or summary.running:
                continue
            last = (self.orch(summary.run_id).status(summary.run_id).results or [{}])[-1]
            flags = [
                QueueFlag(
                    code=f.get("code", ""), message=f.get("message", ""), severity=f.get("severity", "")
                )
                for f in last.get("flags", [])
            ]
            out.append(
                QueueItem(
                    run_id=summary.run_id,
                    filename=summary.filename,
                    block=last.get("block", ""),
                    flags=flags,
                    started=summary.started,
                    parent=summary.parent,
                    overrides=summary.overrides,
                )
            )
        return out

    def has_signed(self, run_id: str) -> bool:
        return self.known(run_id) and SIGNED_MANIFEST in self.signoff.records(run_id)

    def signed(self, run_id: str) -> SignedRecord | None:
        return self.signoff.signed(run_id) if self.known(run_id) else None

    def signed_file(self, run_id: str, which: Literal["docx", "pdf"]) -> bytes | None:
        """The signed copy, served only while it and its manifest match the checkpoint's record."""
        recorded = self.orch(run_id).signed_record(run_id)
        return self.signoff.signed_file(run_id, which, recorded["manifest_sha256"] if recorded else None)

    def verify_signed(self, run_id: str) -> Verification:
        recorded = self.orch(run_id).signed_record(run_id)
        return self.signoff.verify(run_id, recorded["manifest_sha256"] if recorded else None)

    def _read(self, uri: str) -> bytes | None:
        return self.fabric.read(uri) if uri.startswith("fabric://") else None

    def lineage(self, run_id: str, entities: bool = False) -> list[dict]:
        """Element-level lineage records of a run (plan Phase 6 Audit task 1; edp_catalogue.lineage)."""
        run = run_lineage(self.orch(run_id), run_id)
        return lineage_records(self.catalogue, run, self._read, entities=entities)

    def openlineage(self, run_id: str) -> list[dict]:
        return openlineage_events(self.catalogue, run_lineage(self.orch(run_id), run_id))

    def _work(self, run_id: str, fn) -> None:  # noqa: ANN001
        try:
            with self.lock:
                fn()
        except ValueError as exc:
            # A stale request: a decision for a stop the run has already left, or a resume of a run that
            # is no longer stopped mid-block (Orchestrator.review and resume run nothing then).
            log.warning("run %s: request not applied: %s", run_id, exc)
        finally:
            self.running.discard(run_id)

    def view(self, run_id: str) -> RunView:
        # Read "running" before the status: if the run ends between the two reads, a status read
        # first could be a mid-run snapshot reported as finished.
        running = run_id in self.running
        status = self.orch(run_id).status(run_id)
        if status.state == "unknown" and not running:
            raise KeyError(run_id)
        artifacts = [
            {"id": r.id, "block": r.block, "kind": r.artifact.kind, "uri": r.artifact.uri}
            for r in self.catalogue.by_run(run_id)
        ]
        params = self.params.get(run_id, {})
        return RunView(
            status=status,
            running=running,
            upload=self.uploads.get(run_id),
            design=self.designs.get(run_id),
            pipeline=params.get("pipeline", "drawing"),
            artifacts=artifacts,
            domain_pack=params.get("domain_pack"),
            parent=self.parent.get(run_id),
            overrides=params.get("overrides", {}),
        )

    def events(self, run_id: str) -> Iterator[str]:
        sent = 0
        while True:
            history = self.bus.history
            while sent < len(history):
                e = history[sent]
                sent += 1
                if e.subject.startswith("run.") and e.payload.get("run_id") == run_id:
                    yield f"event: {e.subject}\ndata: {json.dumps(e.model_dump())}\n\n"
            if run_id not in self.running:
                yield "event: end\ndata: {}\n\n"
                return
            time.sleep(POLL_SECONDS)


def provider_failure(exc: Exception) -> str:
    """What the person sees when the model provider fails: the error type only, never the request. A
    refusal for rate or credit (HTTP 429) says what to check; the provider's own message is in the gateway's
    usage log (``python -m edp_gateway usage``)."""
    name = type(exc).__name__
    if name == "RateLimitError":
        return (
            "The model provider refused the call (RateLimitError): a rate limit, or no credit left on the "
            "provider account. The gateway usage log has the provider's message."
        )
    return f"The model call failed ({name})"


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Origin ports trusted besides the server's own: the console's Vite dev server (``npm run dev``). Its
# ``/api`` proxy (console/vite.config.ts) rewrites Host to the API's address but passes the page's Origin
# through. console/vite.config.ts sets no port, so this is Vite's own default dev-server port.
DEV_ORIGIN_PORTS = frozenset({5173})


def is_loopback(name: str | None) -> bool:
    """``localhost`` or any loopback IP address (127.0.0.0/8, ::1), not only the three usual names."""
    if not name:
        return False
    if name.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(name.strip("[]")).is_loopback
    except ValueError:
        return False


def _port(url: str) -> int | None:
    try:
        parts = urlsplit(url)
        return parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        return None


def local_only_refusal(method: str, host: str | None, origin: str | None) -> tuple[int, str] | None:
    """Why a request to a console bound to the loopback interface is refused, or None.

    The API has no sign-in (single-user local POC). Without this check any web page open in the
    engineer's browser could start, resume or review runs with a cross-site form post (a "simple"
    request needs no CORS preflight), and a page on a domain re-bound to 127.0.0.1 (DNS rebinding)
    could also read the results. So the Host must be a loopback address, and a state-changing request
    that carries an Origin must come from the console itself: a loopback origin on the same port as
    the Host, or on the Vite dev server's port (``DEV_ORIGIN_PORTS``). Another local web server (a dev
    server on port 3000, say) is a different origin and is refused (security review 2026-11-27,
    docs/security/r1-security-review.md finding 10). Requests without an Origin (curl) pass."""
    try:
        name = urlsplit(f"//{host}").hostname if host else None
    except ValueError:
        name = None
    if not is_loopback(name):
        return 400, "the console API answers only on its loopback address"
    if method in SAFE_METHODS or origin is None:
        return None
    try:
        origin_name = urlsplit(origin).hostname
    except ValueError:
        origin_name = None
    port = _port(origin)
    if not is_loopback(origin_name) or port is None:
        return 403, "cross-site requests are refused"
    if port != _port(f"http://{host}") and port not in DEV_ORIGIN_PORTS:
        return 403, "cross-site requests are refused"
    return None


class LocalOnly:
    """ASGI middleware applying ``local_only_refusal`` (pure ASGI, so the SSE stream is untouched)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            refusal = local_only_refusal(scope["method"], headers.get("host"), headers.get("origin"))
            if refusal:
                status, detail = refusal
                await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(console: Console, local_only: bool = False) -> FastAPI:
    """The console API. ``local_only`` (on when the server binds a loopback address, see ``main``)
    refuses requests that do not come from this machine's own browser pages (``LocalOnly``)."""
    app = FastAPI(title="EDP console API")
    if local_only:
        app.add_middleware(LocalOnly)

    @app.get("/api/blocks", response_model=list[BlockInfo])
    def blocks() -> list[BlockInfo]:
        drawing = [
            BlockInfo(name=b.name, version=b.version, real=b.name in console.real) for b in console.blocks
        ]
        plans = [
            BlockInfo(name=b.name, version=b.version, real=True, pipeline=FLOOR_PLAN)
            for b in console.plan_blocks
        ]
        reads = [
            BlockInfo(name=b.name, version=b.version, real=True, pipeline=FLOOR_PLAN_READ)
            for b in console.read_blocks
        ]
        return drawing + plans + reads

    def sample_files() -> dict[str, Path]:
        files: dict[str, Path] = {}
        for folder in console.golden:
            if folder.is_dir():
                for p in sorted(folder.iterdir()):
                    if p.suffix.lower() in SAMPLE_SUFFIXES:
                        files.setdefault(p.name, p)
        return files

    @app.get("/api/samples", response_model=list[str])
    def samples() -> list[str]:
        return sorted(sample_files())

    @app.post("/api/runs/sample", response_model=StartedRun)
    def run_sample(name: str, domain_pack: str | None = None, review_readings: bool = False) -> StartedRun:
        path = sample_files().get(name)
        if path is None:
            raise HTTPException(status_code=404, detail=f"no sample drawing named {name!r}")
        if domain_pack is None and name.startswith(CONSTRUCTION_SAMPLE_PREFIX):
            domain_pack = "construction"  # construction golden set (edp_eval.synth.construction)
        pipeline = FLOOR_PLAN_READ if name.startswith(FLOOR_PLAN_SAMPLE_PREFIX) else None
        return console.start(
            path.name,
            path.read_bytes(),
            data_class="synthetic",
            domain_pack=domain_pack,
            pipeline=pipeline,
            review_readings=review_readings,
        )

    @app.post("/api/runs", response_model=StartedRun)
    async def run_upload(
        file: UploadFile,
        domain_pack: str | None = None,
        pipeline: str | None = None,
        review_readings: bool = False,
    ) -> StartedRun:
        """Upload a drawing; ``pipeline=floor_plan_read`` reads a floor-plan DXF into a plan (phase C)."""
        if pipeline not in (None, FLOOR_PLAN_READ):
            raise HTTPException(status_code=422, detail=f"unknown pipeline {pipeline!r}")
        try:
            return console.start(
                file.filename or "upload",
                await file.read(),
                domain_pack=domain_pack,
                pipeline=pipeline,
                review_readings=review_readings,
            )
        except LookupError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except UnsupportedTypeError as exc:
            raise HTTPException(status_code=415, detail={"code": exc.code, "message": str(exc)}) from exc

    @app.get("/api/runs/{run_id}", response_model=RunView)
    def run_view(run_id: str) -> RunView:
        try:
            return console.view(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}") from exc

    @app.get("/api/runs/{run_id}/events")
    def run_events(run_id: str) -> StreamingResponse:
        return StreamingResponse(console.events(run_id), media_type="text/event-stream")

    @app.post("/api/runs/{run_id}/review")
    def review(run_id: str, decision: ReviewDecision) -> dict[str, str]:
        status = console.orch(run_id).status(run_id)
        if status.state != "awaiting_review":
            raise HTTPException(status_code=409, detail=f"run {run_id} is not waiting for review")
        stopped = (status.results or [{}])[-1].get("block")
        if decision.block is not None and decision.block != stopped:
            raise HTTPException(
                status_code=409,
                detail=f"run {run_id} is waiting for review of {stopped}, not {decision.block}",
            )
        # Pin the decision to the stop seen now: a second request queued behind the first is refused
        # by the orchestrator once the run has moved on to its next stop.
        if decision.decision == "approve" and console.signoff.required({"results": status.results}):
            if console.signoff.is_signed(run_id):
                raise HTTPException(
                    status_code=409, detail=f"run {run_id} is already signed off; it is locked"
                )
            if not decision.reviewer.strip():
                raise HTTPException(status_code=422, detail="sign-off needs the reviewer (a role)")
        try:
            console.review(run_id, decision, block=decision.block or stopped)
        except CorrectionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"run_id": run_id, "decision": decision.decision}

    @app.get("/api/runs", response_model=list[RunSummary])
    def runs() -> list[RunSummary]:
        return console.runs()

    @app.get("/api/runs/{run_id}/source")
    def source(run_id: str) -> Response:
        """The uploaded image of a scan run, drawn under what was read (images only)."""
        up = console.uploads.get(run_id)
        if up is None:
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}")
        if up.kind != "image":
            raise HTTPException(status_code=415, detail="only scan images are served")
        data = console.fabric.read(up.uri)
        media = "image/tiff"
        if data[:4] == b"\x89PNG":
            media = "image/png"
        elif data[:2] == b"\xff\xd8":
            media = "image/jpeg"
        return Response(content=data, media_type=media)

    @app.get("/api/runs/{run_id}/mesh", response_model=Mesh)
    def mesh(run_id: str) -> Mesh:
        up = console.uploads.get(run_id)
        if up is None:
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}")
        if up.kind not in ("step", "iges", "stl"):
            raise HTTPException(status_code=415, detail="only 3D models have a mesh")
        try:
            return console.mesh(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/model", response_model=Mesh)
    def model(run_id: str) -> Mesh:
        """The model block 5 generated from the drawing, or a floor plan's 3D model."""
        if not console.known(run_id):
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}")
        try:
            return console.model_mesh(run_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/report.docx")
    def report_docx(run_id: str) -> Response:
        data = console.report_file(run_id, "docx")
        if data is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} has no report document")
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-report.docx"'},
        )

    @app.get("/api/runs/{run_id}/report.pdf")
    def report_pdf(run_id: str) -> Response:
        data = console.report_file(run_id, "pdf")
        if data is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} has no report PDF")
        return Response(
            content=data,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-report.pdf"'},
        )

    def signed_or_404(run_id: str) -> None:
        # Existence only: a manifest that no longer parses must still reach /signed/verify.
        if not console.has_signed(run_id):
            raise HTTPException(status_code=404, detail=f"run {run_id} has no signed report")

    @app.get("/api/runs/{run_id}/signed", response_model=SignedRecord)
    def signed(run_id: str) -> SignedRecord:
        """The signed copy's manifest (deck slide 77; OD-77). 404 before sign-off."""
        signed_or_404(run_id)
        try:
            record = console.signed(run_id)
        except (OSError, ValueError) as exc:
            raise HTTPException(
                status_code=409, detail=f"the sign-off manifest of run {run_id} is unreadable"
            ) from exc
        if record is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} has no signed report")
        return record

    @app.get("/api/runs/{run_id}/signed/verify", response_model=Verification)
    def signed_verify(run_id: str) -> Verification:
        """Recompute every hash in the manifest; ``intact`` is false and ``problems`` lists each change."""
        signed_or_404(run_id)
        return console.verify_signed(run_id)

    def signed_file(run_id: str, which: Literal["docx", "pdf"]) -> bytes:
        signed_or_404(run_id)
        try:
            data = console.signed_file(run_id, which)
        except SignOffError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if data is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} has no signed report")
        return data

    @app.get("/api/runs/{run_id}/signed.docx")
    def signed_docx(run_id: str) -> Response:
        return Response(
            content=signed_file(run_id, "docx"),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-report-signed.docx"'},
        )

    @app.get("/api/runs/{run_id}/signed.pdf")
    def signed_pdf(run_id: str) -> Response:
        return Response(
            content=signed_file(run_id, "pdf"),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-report-signed.pdf"'},
        )

    def known(run_id: str) -> None:
        if run_id not in console.running and console.orch(run_id).status(run_id).state == "unknown":
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}")

    @app.get("/api/runs/{run_id}/lineage")
    def lineage(run_id: str, entities: bool = False) -> list[dict]:
        """Element-level lineage, one record per output item (plan Phase 6 Audit task 1; AC-P6-05)."""
        known(run_id)
        return console.lineage(run_id, entities=entities)

    @app.get("/api/runs/{run_id}/lineage.jsonl")
    def lineage_jsonl(run_id: str, entities: bool = False) -> Response:
        known(run_id)
        return Response(
            content=to_jsonl(console.lineage(run_id, entities=entities)),
            media_type="application/x-ndjson",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-lineage.jsonl"'},
        )

    @app.get("/api/runs/{run_id}/openlineage.json")
    def openlineage(run_id: str) -> list[dict]:
        """OpenLineage RunEvents (spec 2-0-2 shape; no client library, nothing sent to Marquez)."""
        known(run_id)
        return console.openlineage(run_id)

    @app.get("/api/review-queue", response_model=list[QueueItem])
    def review_queue() -> list[QueueItem]:
        return console.review_queue()

    @app.post("/api/runs/{run_id}/resume")
    def resume(run_id: str) -> dict[str, str]:
        known(run_id)
        state = "running" if run_id in console.running else console.orch(run_id).status(run_id).state
        if state != "stopped":
            raise HTTPException(status_code=409, detail=f"run {run_id} is {state}, not stopped mid-block")
        console.resume(run_id)
        return {"run_id": run_id, "resumed": "true"}

    @app.post("/api/runs/{run_id}/rerun", response_model=StartedRun)
    def rerun(run_id: str, body: Rerun) -> StartedRun:
        try:
            return console.rerun(run_id, body.overrides)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}") from exc
        except OverrideError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/chat", response_model=ChatStatus)
    def chat_status() -> ChatStatus:
        return console.chat_status()

    @app.post("/api/runs/{run_id}/chat", response_model=CitedAnswer)
    def chat(run_id: str, q: ChatQuestion) -> CitedAnswer:
        if not q.question.strip():
            raise HTTPException(status_code=400, detail="Ask a question first")
        if console.orch(run_id).status(run_id).state == "unknown":
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}")
        if not console.chat_status().available:
            raise HTTPException(status_code=503, detail=console.chat_status().reason)
        try:
            return console.ask(run_id, q)
        except GatewayError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - provider errors: report the type, never the request
            raise HTTPException(status_code=502, detail=provider_failure(exc)) from exc

    @app.post("/api/designs/chat", response_model=DesignChatReply)
    def design_chat(body: DesignChat) -> DesignChatReply:
        """Design a floor plan through chat, or change one (``run_id``): OD-79."""
        if not body.message.strip():
            raise HTTPException(status_code=400, detail="Describe the floor plan first")
        if console.plans is None:
            raise HTTPException(
                status_code=503, detail="the floor-plan block (edp-floorplan) is not installed"
            )
        if body.run_id is not None and body.run_id not in console.designs:
            if console.is_read(body.run_id):
                raise HTTPException(
                    status_code=409, detail=f"run {body.run_id} was read from a drawing; change the drawing"
                )
            if body.run_id in console.uploads:
                raise HTTPException(
                    status_code=409, detail=f"run {body.run_id} is a drawing, not a floor plan"
                )
            raise HTTPException(status_code=404, detail=f"unknown run {body.run_id}")
        if not console.chat_status().available:
            raise HTTPException(status_code=503, detail=console.chat_status().reason)
        try:
            return console.design_chat(body)
        except GatewayError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - provider errors: report the type, never the request
            raise HTTPException(status_code=502, detail=provider_failure(exc)) from exc

    def _designed(run_id: str) -> None:
        if console.plans is None:
            raise HTTPException(status_code=503, detail="the floor-plan block is not installed")
        if run_id not in console.designs:
            if console.is_read(run_id):
                raise HTTPException(status_code=409, detail=f"run {run_id} was read from a drawing")
            raise HTTPException(status_code=404, detail=f"run {run_id} was not designed")

    @app.post("/api/designs/{run_id}/proposals", response_model=DesignProposals)
    def design_proposals(run_id: str, body: ProposeRequest) -> DesignProposals:
        """AI proposes, the engine disposes (stage D7, OD-90): proposals for a designed run, each validated,
        verified on the whole design and approved, referred or rejected, with foresight paths."""
        _designed(run_id)
        if body.ask_model and not console.chat_status().available:
            raise HTTPException(status_code=503, detail=console.chat_status().reason)
        try:
            result, _cost = console.propose(run_id, body)
        except GatewayError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return result

    @app.post("/api/designs/{run_id}/accept", response_model=AcceptReply)
    def design_accept(run_id: str, body: AcceptRequest) -> AcceptReply:
        """The person accepts edits; the engine checks them once more and a new run starts as a change."""
        _designed(run_id)
        try:
            return console.accept(run_id, body)
        except EditError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/scene")
    def run_scene(run_id: str) -> JSONResponse:
        """The run's plan as a Pascal Editor scene graph, for the 3D editor (stage D9, OD-92)."""
        if not console.known(run_id):
            raise HTTPException(status_code=404, detail=f"no run {run_id}")
        try:
            return JSONResponse(console.run_scene(run_id))
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    def _floor_plan_run(run_id: str) -> None:
        if not (run_id in console.designs or console.is_read(run_id)):
            raise HTTPException(status_code=404, detail=f"run {run_id} is not a floor-plan run")

    @app.post("/api/runs/{run_id}/scene/check", response_model=SceneReply)
    def scene_check(run_id: str, body: SceneEdit) -> SceneReply:
        """An edited scene read back and disposed of by the engine; nothing starts."""
        from edp_floorplan.scene_read import SceneError

        _floor_plan_run(run_id)
        try:
            return console.scene_check(run_id, body)
        except SceneError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/runs/{run_id}/scene/accept", response_model=SceneReply)
    def scene_accept(run_id: str, body: SceneEdit) -> SceneReply:
        """The person accepts a plan edited in 3D: checked once more, and a change run starts."""
        from edp_floorplan.scene_read import SceneError

        _floor_plan_run(run_id)
        try:
            return console.scene_accept(run_id, body)
        except (SceneError, EditError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/plan.ifc")
    def plan_ifc(run_id: str) -> Response:
        """The plan as an IFC4 file, written by Pascal's exporter (stage D9)."""
        _floor_plan_run(run_id)
        try:
            data = console.plan_ifc(run_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return Response(
            content=data,
            media_type="application/x-step",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-plan.ifc"'},
        )

    @app.get("/api/runs/{run_id}/design", response_model=list[DesignInfo])
    def design(run_id: str) -> list[DesignInfo]:
        """The design-chat turns that led to a floor-plan run, oldest first."""
        if run_id not in console.designs:
            raise HTTPException(status_code=404, detail=f"run {run_id} was not designed through the chat")
        return console.design_history(run_id)

    @app.get("/api/runs/{run_id}/plan.dxf")
    def plan_dxf(run_id: str) -> Response:
        """The plan drawing: written by fp_design, or the uploaded drawing a plan was read from."""
        data = console.block_output(run_id, "fp_design", "dxf") if run_id in console.designs else None
        if console.is_read(run_id):
            upload = console.uploads[run_id]
            if upload.kind == "dxf":
                data = console.fabric.read(upload.uri)
            elif (uri := console._artifact_uri(run_id, "floor_plan")) is not None:
                # A plan read from a 3D model or an IFC file: its drawing, written from the plan read.
                data = write_dxf(FloorPlan.model_validate_json(console.fabric.read(uri)))[0]
        if data is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} has no plan drawing")
        return Response(
            content=data,
            media_type="application/dxf",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-plan.dxf"'},
        )

    @app.get("/api/usage", response_model=Spend)
    def usage() -> Spend:
        if not console.chat_status().available:
            return Spend(spent_usd=0.0, calls=0)
        log = console.gateway().usage
        return Spend(spent_usd=log.spent_usd(), calls=len(log.calls()))

    @app.get("/api/artifact")
    def artifact(uri: str) -> dict:
        refused = HTTPException(status_code=400, detail="only block outputs in the cleaned zone can be read")
        # The prefix alone is not enough: "fabric://cleaned/../raw/..." passed it and served raw-zone
        # files (security review 2026-11-26, docs/security/r1-security-review.md), so the resolved path
        # must also lie in the cleaned zone.
        if not uri.startswith("fabric://cleaned/") or ".." in uri.split("/"):
            raise refused
        try:
            path = console.fabric.resolve(uri)
            if not path.resolve().is_relative_to((console.fabric.root / "cleaned").resolve()):
                raise refused
            return json.loads(path.read_bytes())
        except (OSError, ValueError) as exc:  # missing, a folder, or not JSON
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/icons/{name:path}")
    def pascal_icon(name: str) -> Response:
        """A plain stand-in for one of Pascal Editor's panel icons (stage D9, OD-92): its own icons carry no
        licence (Pascal's ASSETS.md) and are not shipped, so each draws as a tile with the name's first
        letter.
        """
        stem = name.rsplit("/", 1)[-1].split(".", 1)[0]
        letter = next((ch.upper() for ch in stem if ch.isalnum()), "?")
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            '<rect x="2" y="2" width="20" height="20" rx="5" fill="#8a94a6" fill-opacity="0.28"/>'
            f'<text x="12" y="16.5" font-family="sans-serif" font-size="12" text-anchor="middle" '
            f'fill="#5b6475">{letter}</text></svg>'
        )
        return Response(content=svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})

    if CONSOLE_DIST.is_dir():
        app.mount("/", ConsoleFiles(directory=CONSOLE_DIST, html=True), name="console")
    return app


def main() -> None:
    import uvicorn

    ap = argparse.ArgumentParser(prog="python -m edp_orchestrator.server", description=__doc__)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument(
        "--golden",
        type=Path,
        nargs="*",
        default=[],
        help="folders of sample drawings and models to offer in the console",
    )
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    # Bound to this machine only (the default, or any loopback address such as 127.0.0.2): refuse cross-site
    # and DNS-rebinding requests. On any other address the API is open to the network with no sign-in
    # (docs/runbooks/console.md).
    local_only = is_loopback(args.host)
    app = create_app(Console(args.data_dir, args.golden), local_only=local_only)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
