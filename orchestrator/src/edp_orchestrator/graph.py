"""Orchestrator: LangGraph planner graph over the block pipeline (plan §2.2, Phase 1; ADR-0001).

- Planner node publishes ``run.planned`` with run id, stages and blocks (Appendix B).
  It runs the R1 pipeline in order; planning from chat through the Model
  Gateway comes later.
- One node per block, called through ``edp_kit.run_block``, which publishes the
  ``run.block.*`` events. Outputs are registered in the Data Catalogue with
  their source locators.
- Checkpointer: SQLite locally, Postgres later (ADR-0008). A run that stops on
  an error resumes from the last completed block (plan Phase 1 exit criterion).
- Human review: a block result with status ``needs_review`` pauses the run
  before the next block until a reviewer decides (plan Phase 1 "interrupt
  points for human review", principle 3). Every decision is kept in
  ``reviews`` with the block, reviewer and time, for the audit trail (plan
  Phase 6 Audit task 1). Runs checkpointed before ``reviews`` existed have
  none; ``edp_orchestrator.audit`` recovers theirs from checkpoint history.
- Each block runs once per run. A review decision continues from the review
  stop and runs no block again; ``resume`` runs only the block that did not
  complete; a change a person asks for is a new run (console ``/rerun``).
  Tests: ``tests/test_platform_review_reruns.py``.
- Each block result records the block version, the URIs it read and its start
  and end times (UTC), for the lineage export (``edp_orchestrator.audit``).
- Sign-off (deck slide 77, OD-77): with a ``signer``, approving a stop flagged
  ``SIGN_OFF_REQUIRED`` first writes the locked signed copy (``edp_orchestrator.signoff``) and
  keeps its manifest URI and hash in the review entry; if that fails, no decision is recorded.
  A run id with a signed copy is never started again.
"""

import operator
import sqlite3
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from edp_catalogue import Catalogue
from edp_contracts import Artifact, Block, BlockRequest
from edp_contracts.events import RUN_PLANNED
from edp_kit import EventBus, run_block
from edp_orchestrator.signoff import SignOff

INPUT = "input"
REVIEW = "review"


class RunState(TypedDict, total=False):
    run_id: str
    artifacts: Annotated[list[dict[str, Any]], operator.add]  # {"block", "catalogue_id", "artifact"}
    # {"block", "status", "flags", "metrics", "version", "inputs", "started", "completed"}
    results: Annotated[list[dict[str, Any]], operator.add]
    pending_next: str | None
    decision: dict[str, str] | None  # the decision for the current review stop; reset by the next block
    # {"block", "decision", "reviewer", "at"}; a sign-off adds "signed": {"manifest_uri", "manifest_sha256"}
    reviews: Annotated[list[dict[str, Any]], operator.add]
    params: dict[str, Any]  # passed to every block, e.g. {"data_class": "synthetic"} (OD-39)


class RunStatus(BaseModel):
    run_id: str
    state: Literal["completed", "awaiting_review", "stopped", "rejected", "unknown"]
    next: list[str]
    results: list[dict[str, Any]]
    reviews: list[dict[str, Any]] = []
    error: str | None = None


class Orchestrator:
    def __init__(
        self,
        blocks: Sequence[Block],
        catalogue: Catalogue,
        bus: EventBus,
        checkpoint_path: Path | str,
        signer: SignOff | None = None,
    ) -> None:
        self.blocks = list(blocks)
        self.signer = signer
        self.catalogue = catalogue
        self.bus = bus
        self._conn = sqlite3.connect(checkpoint_path, check_same_thread=False)
        self.app = self._build().compile(checkpointer=SqliteSaver(self._conn), interrupt_before=[REVIEW])

    # --- public API -------------------------------------------------------------------

    def start(
        self, run_id: str, inputs: Sequence[Artifact], params: dict[str, Any] | None = None
    ) -> RunStatus:
        if self.app.get_state(self._config(run_id)).values:
            raise ValueError(f"run {run_id!r} already exists; use resume()")
        if self.signer is not None and self.signer.is_signed(run_id):
            raise ValueError(f"run {run_id!r} has a locked signed report; a change is a new run")
        initial: RunState = {
            "run_id": run_id,
            "artifacts": [
                {"block": INPUT, "catalogue_id": None, "artifact": a.model_dump(mode="json")} for a in inputs
            ],
            "results": [],
            "pending_next": None,
            "decision": None,
            "params": dict(params or {}),
        }
        return self._invoke(run_id, initial)

    def resume(self, run_id: str) -> RunStatus:
        """Continue a run that stopped mid-block (an error, or a restart) from its last checkpoint.

        Only the block that did not complete runs again. A run at a review stop goes on through
        ``review()``, and a finished run is never resumed: both raise ``ValueError`` and run nothing.
        """
        snap = self.app.get_state(self._config(run_id))
        if REVIEW in snap.next:
            raise ValueError(f"run {run_id!r} is waiting for review; use review()")
        if not snap.next:
            raise ValueError(f"run {run_id!r} is not stopped mid-block")
        return self._invoke(run_id, None)

    def review(
        self,
        run_id: str,
        decision: Literal["approve", "reject"],
        reviewer: str,
        block: str | None = None,
        replace: Callable[[str, list[dict[str, Any]]], tuple[list[dict[str, Any]], dict[str, Any]]]
        | None = None,
    ) -> RunStatus:
        """Record a decision for the current review stop and continue (or end) the run.

        ``block`` names the block the reviewer saw stop. When given, a decision made for an
        earlier stop (a second click, a queued request) is refused instead of applied to the next
        stop, e.g. the engineer sign-off of block 8.

        ``replace`` (an approval only) is called with the stopped block and the run's artifacts, and
        returns new artifact entries, each ``{"block", "catalogue_id", "artifact", "supersedes": uri}``,
        and details for the review entry (e.g. the corrections of a reading review, edp_kit.readings).
        Later blocks read the new artifacts in place of the ones they supersede; those stay stored.
        It may raise ``ValueError``: nothing is then recorded and the run stays at review.
        """
        snap = self.app.get_state(self._config(run_id))
        if REVIEW not in snap.next:
            raise ValueError(f"run {run_id!r} is not waiting for review")
        results = (snap.values or {}).get("results") or [{}]
        stopped = results[-1].get("block")
        if block is not None and block != stopped:
            raise ValueError(f"run {run_id!r} is waiting for review of {stopped}, not {block}")
        entry: dict[str, Any] = {"block": stopped, "decision": decision, "reviewer": reviewer, "at": _now()}
        update: dict[str, Any] = {}
        if decision == "approve" and replace is not None:
            added, details = replace(stopped, list((snap.values or {}).get("artifacts") or []))
            if added:
                update["artifacts"] = added
            entry.update(details)
        if decision == "approve" and self.signer is not None and self.signer.required(snap.values or {}):
            # Raises SignOffError (a ValueError) when refused: nothing is recorded, the run stays at review.
            entry["signed"] = self.signer.sign(run_id, snap.values or {}, self.blocks, reviewer, entry["at"])
        self.app.update_state(
            self._config(run_id),
            {"decision": {"decision": decision, "reviewer": reviewer}, "reviews": [entry], **update},
        )
        return self._invoke(run_id, None)

    def signed_record(self, run_id: str) -> dict[str, str] | None:
        """The signed copy's manifest URI and hash kept in the review entry, or None."""
        values = self.app.get_state(self._config(run_id)).values or {}
        for r in reversed(values.get("reviews") or []):
            if r.get("signed"):
                return dict(r["signed"])
        return None

    def status(self, run_id: str, error: str | None = None) -> RunStatus:
        snap = self.app.get_state(self._config(run_id))
        values = snap.values or {}
        nxt = list(snap.next)
        decision = (values.get("decision") or {}).get("decision")
        if not values:
            state = "unknown"
        elif decision == "reject" and not nxt:
            state = "rejected"
        elif REVIEW in nxt:
            state = "awaiting_review"
        elif nxt:
            state = "stopped"
        else:
            state = "completed"
        return RunStatus(
            run_id=run_id,
            state=state,
            next=nxt,
            results=values.get("results", []),
            reviews=values.get("reviews") or [],
            error=error,
        )

    # --- graph ------------------------------------------------------------------------

    def _invoke(self, run_id: str, payload: RunState | None) -> RunStatus:
        try:
            self.app.invoke(payload, self._config(run_id))
        except Exception as exc:  # the checkpoint keeps every completed block
            return self.status(run_id, error=f"{type(exc).__name__}: {exc}")
        return self.status(run_id)

    @staticmethod
    def _config(run_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": run_id}}

    def _build(self) -> StateGraph:
        names = [b.name for b in self.blocks]
        g = StateGraph(RunState)
        g.add_node("planner", self._planner)
        for i, block in enumerate(self.blocks):
            nxt = names[i + 1] if i + 1 < len(names) else END
            g.add_node(block.name, self._block_node(block, nxt))
            g.add_conditional_edges(block.name, self._after_block, [REVIEW, nxt])
        g.add_node(REVIEW, self._review)
        g.add_conditional_edges(REVIEW, self._after_review, [*names, END])
        g.add_edge(START, "planner")
        g.add_edge("planner", names[0])
        return g

    def _planner(self, state: RunState) -> dict[str, Any]:
        stages = [b.name for b in self.blocks]
        self.bus.publish(
            RUN_PLANNED,
            {"run_id": state["run_id"], "stages": stages, "blocks": {b.name: b.version for b in self.blocks}},
        )
        return {}

    def _block_node(self, block: Block, nxt: str):  # noqa: ANN202 - LangGraph node
        def node(state: RunState) -> dict[str, Any]:
            run_id = state["run_id"]
            inputs = _select_inputs(state.get("artifacts", []), block.accepts)
            if not inputs:
                raise ValueError(f"no input of kinds {sorted(block.accepts)} for {block.name}")
            req = BlockRequest(run_id=run_id, inputs=inputs, params=state.get("params") or {})
            started = _now()
            result = run_block(block, req, self.bus)
            if result.status == "failed":
                raise RuntimeError(f"block {block.name} failed: {[f.message for f in result.flags]}")
            produced = [
                {
                    "block": block.name,
                    "catalogue_id": self.catalogue.register(run_id, block.name, block.version, a),
                    "artifact": a.model_dump(mode="json"),
                }
                for a in result.outputs
            ]
            record = {
                "block": block.name,
                "status": result.status,
                "metrics": result.metrics,
                "flags": [f.model_dump(mode="json") for f in result.flags],
                "version": block.version,
                "inputs": [a.uri for a in inputs],
                "started": started,
                "completed": _now(),
            }
            return {"artifacts": produced, "results": [record], "pending_next": nxt, "decision": None}

        return node

    @staticmethod
    def _after_block(state: RunState) -> str:
        last = state["results"][-1]
        return REVIEW if last["status"] == "needs_review" else (state.get("pending_next") or END)

    @staticmethod
    def _review(state: RunState) -> dict[str, Any]:
        if not state.get("decision"):
            raise RuntimeError("review node reached without a decision")
        return {}

    @staticmethod
    def _after_review(state: RunState) -> str:
        decision = state.get("decision") or {}
        if decision.get("decision") != "approve":
            return END
        return state.get("pending_next") or END


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _select_inputs(artifacts: list[dict[str, Any]], accepts: set[str]) -> list[Artifact]:
    """Per accepted kind: pipeline outputs if any exist, otherwise the run's uploaded inputs."""
    chosen: list[Artifact] = []
    # A reviewed artifact (e.g. a corrected design graph) stands in for the one it supersedes.
    superseded = {a["supersedes"] for a in artifacts if a.get("supersedes")}
    for kind in sorted(accepts):
        of_kind = [
            a for a in artifacts if a["artifact"]["kind"] == kind and a["artifact"]["uri"] not in superseded
        ]
        produced = [a for a in of_kind if a["block"] != INPUT]
        chosen.extend(Artifact.model_validate(a["artifact"]) for a in (produced or of_kind))
    return chosen
