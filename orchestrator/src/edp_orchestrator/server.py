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

Usage: ``uv run python -m edp_orchestrator.server --data-dir var [--port 8765] [--golden DIR ...]``
"""

import argparse
import ipaddress
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.types import ASGIApp, Receive, Scope, Send

from edp_b1_parser.mesh import Mesh, mesh_of
from edp_catalogue import Catalogue
from edp_catalogue.answer import CitedAnswer, Turn, cited_answer, facts_from_run
from edp_catalogue.lineage import lineage_records, openlineage_events, to_jsonl
from edp_contracts import Block
from edp_contracts.registry import discover_blocks
from edp_fabric import FabricStore, IngestResult, UnsupportedTypeError
from edp_gateway import DataClass, Gateway, GatewayConfig, GatewayError
from edp_kit import InMemoryEventBus, OverrideError, parse_overrides
from edp_orchestrator.audit import run_lineage
from edp_orchestrator.graph import Orchestrator, RunStatus
from edp_orchestrator.signoff import SIGNED_MANIFEST, SignedRecord, SignOff, SignOffError, Verification
from edp_orchestrator.stubs import stub_blocks

log = logging.getLogger(__name__)

CONSOLE_DIST = Path(__file__).resolve().parents[3] / "console" / "dist"
POLL_SECONDS = 0.2
SAMPLE_SUFFIXES = {".dxf", ".dwg", ".pdf", ".step", ".stp", ".igs", ".iges", ".stl"}
SAMPLE_SUFFIXES |= {".png", ".jpg", ".jpeg", ".tif", ".tiff"}  # scans (ADR-0007)
CONSTRUCTION_SAMPLE_PREFIX = "con-"  # samples from edp_eval.synth.construction run with that domain pack


class StartedRun(BaseModel):
    run_id: str
    upload: IngestResult


class ReviewDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reviewer: str
    # The block whose review stop the reviewer saw. The console sends it; when it is left out, the
    # block stopped when the request arrives is used. A decision for an earlier stop is refused.
    block: str | None = None


class BlockInfo(BaseModel):
    name: str
    version: str
    real: bool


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
    upload: IngestResult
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
        self.uploads[rec.run_id] = rec.upload
        self.data_class[rec.run_id] = rec.data_class
        self.params[rec.run_id] = rec.params
        self.started[rec.run_id] = rec.started
        if rec.parent:
            self.parent[rec.run_id] = rec.parent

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
        status = self.orchestrator.status(run_id)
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
        for run_id, up in self.uploads.items():
            out.append(
                RunSummary(
                    run_id=run_id,
                    filename=up.filename,
                    kind=up.kind,
                    data_class=self.data_class.get(run_id, "client"),
                    state=self.orchestrator.status(run_id).state,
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

    def model_mesh(self, run_id: str) -> Mesh:
        """Triangles of the model block 5 generated, for the viewer (cached per run)."""
        key = f"{run_id}#model"
        if key not in self.meshes:
            step = self.block_output(run_id, "b5_opencad", "step")
            if step is None:
                raise LookupError(f"run {run_id} has no generated model yet")
            self.meshes[key] = mesh_of(step, "step")
        return self.meshes[key]

    def start(
        self, filename: str, data: bytes, data_class: DataClass = "client", domain_pack: str | None = None
    ) -> StartedRun:
        with self.write_lock:
            upload = self.fabric.ingest(filename, data, uploader="console")
        # Blocks 4 to 8 run only for a run that names its domain pack (edp_kit.passthrough).
        params: dict = {"data_class": data_class}
        if domain_pack:
            params["domain_pack"] = domain_pack
        return self._launch(upload, params)

    def rerun(self, run_id: str, changes: dict[str, float]) -> StartedRun:
        """The same drawing again with a person's changes (edp_kit.overrides); a new run, so the
        first one and its report stay as they were."""
        if run_id not in self.uploads:
            raise KeyError(run_id)
        params = dict(self.params[run_id])
        if not params.get("domain_pack"):
            raise OverrideError("changes need a run with a domain pack (blocks 4 to 8)")
        params["overrides"] = parse_overrides(changes)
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
        with self.write_lock, self.records.open("a+b") as f:
            # A line cut short by an earlier crash has no newline: start on a new line so this record
            # does not join it (and is not skipped with it on the next start).
            torn = f.seek(0, os.SEEK_END) > 0 and f.seek(-1, os.SEEK_END) >= 0 and f.read(1) != b"\n"
            f.write((b"\n" if torn else b"") + (rec.model_dump_json() + "\n").encode("utf-8"))
        self._remember(rec)
        self.running.add(run_id)
        threading.Thread(
            target=self._work,
            args=(run_id, lambda: self.orchestrator.start(run_id, [upload.as_artifact()], params)),
            daemon=True,
        ).start()
        return StartedRun(run_id=run_id, upload=upload)

    def review(self, run_id: str, decision: ReviewDecision, block: str | None = None) -> None:
        """Apply a decision to the review stop of ``block`` (default: ``decision.block``). Two decisions
        queued for one stop cannot reach the next one: the orchestrator refuses the second, so a
        second approval of block 6 never signs off block 8."""
        stop = block or decision.block
        self.running.add(run_id)
        threading.Thread(
            target=self._work,
            args=(
                run_id,
                lambda: self.orchestrator.review(run_id, decision.decision, decision.reviewer, block=stop),
            ),
            daemon=True,
        ).start()

    def resume(self, run_id: str) -> None:
        """Continue a run that stopped mid-block (an error, or a server restart) from its checkpoint."""
        self.running.add(run_id)
        threading.Thread(
            target=self._work, args=(run_id, lambda: self.orchestrator.resume(run_id)), daemon=True
        ).start()

    def review_queue(self) -> list[QueueItem]:
        """Runs waiting for a reviewer, newest first, with the flags of the block that stopped."""
        out = []
        for summary in self.runs():
            if summary.state != "awaiting_review" or summary.running:
                continue
            last = (self.orchestrator.status(summary.run_id).results or [{}])[-1]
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
        return run_id in self.uploads and SIGNED_MANIFEST in self.signoff.records(run_id)

    def signed(self, run_id: str) -> SignedRecord | None:
        return self.signoff.signed(run_id) if run_id in self.uploads else None

    def signed_file(self, run_id: str, which: Literal["docx", "pdf"]) -> bytes | None:
        """The signed copy, served only while it and its manifest match the checkpoint's record."""
        recorded = self.orchestrator.signed_record(run_id)
        return self.signoff.signed_file(run_id, which, recorded["manifest_sha256"] if recorded else None)

    def verify_signed(self, run_id: str) -> Verification:
        recorded = self.orchestrator.signed_record(run_id)
        return self.signoff.verify(run_id, recorded["manifest_sha256"] if recorded else None)

    def _read(self, uri: str) -> bytes | None:
        return self.fabric.read(uri) if uri.startswith("fabric://") else None

    def lineage(self, run_id: str, entities: bool = False) -> list[dict]:
        """Element-level lineage records of a run (plan Phase 6 Audit task 1; edp_catalogue.lineage)."""
        run = run_lineage(self.orchestrator, run_id)
        return lineage_records(self.catalogue, run, self._read, entities=entities)

    def openlineage(self, run_id: str) -> list[dict]:
        return openlineage_events(self.catalogue, run_lineage(self.orchestrator, run_id))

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
        status = self.orchestrator.status(run_id)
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
        return [
            BlockInfo(name=b.name, version=b.version, real=b.name in console.real) for b in console.blocks
        ]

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
    def run_sample(name: str, domain_pack: str | None = None) -> StartedRun:
        path = sample_files().get(name)
        if path is None:
            raise HTTPException(status_code=404, detail=f"no sample drawing named {name!r}")
        if domain_pack is None and name.startswith(CONSTRUCTION_SAMPLE_PREFIX):
            domain_pack = "construction"  # construction golden set (edp_eval.synth.construction)
        return console.start(path.name, path.read_bytes(), data_class="synthetic", domain_pack=domain_pack)

    @app.post("/api/runs", response_model=StartedRun)
    async def run_upload(file: UploadFile, domain_pack: str | None = None) -> StartedRun:
        try:
            return console.start(file.filename or "upload", await file.read(), domain_pack=domain_pack)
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
        status = console.orchestrator.status(run_id)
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
        console.review(run_id, decision, block=decision.block or stopped)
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
        """The model block 5 generated from the drawing."""
        if run_id not in console.uploads:
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}")
        try:
            return console.model_mesh(run_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/report.docx")
    def report_docx(run_id: str) -> Response:
        data = console.block_output(run_id, "b8_report", "docx") if run_id in console.uploads else None
        if data is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} has no report document")
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-report.docx"'},
        )

    @app.get("/api/runs/{run_id}/report.pdf")
    def report_pdf(run_id: str) -> Response:
        data = console.block_output(run_id, "b8_report", "pdf") if run_id in console.uploads else None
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
        if run_id not in console.running and console.orchestrator.status(run_id).state == "unknown":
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
        state = "running" if run_id in console.running else console.orchestrator.status(run_id).state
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
        if console.orchestrator.status(run_id).state == "unknown":
            raise HTTPException(status_code=404, detail=f"unknown run {run_id}")
        if not console.chat_status().available:
            raise HTTPException(status_code=503, detail=console.chat_status().reason)
        try:
            return console.ask(run_id, q)
        except GatewayError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - provider errors: report the type, never the request
            detail = f"The model call failed ({type(exc).__name__})"
            raise HTTPException(status_code=502, detail=detail) from exc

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

    if CONSOLE_DIST.is_dir():
        app.mount("/", StaticFiles(directory=CONSOLE_DIST, html=True), name="console")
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
