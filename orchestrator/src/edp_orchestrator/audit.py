"""Audit trail of a run for the lineage export (plan Phase 6 Audit task 1; AC-P6-05).

Turns the orchestrator's checkpoint of a run into ``edp_catalogue.lineage.RunLineage``: per block
its version, status, the URIs it read, start and end times, the model calls it reported
(``metrics["model_calls"]``) and the reviewer's decision when it stopped for review.

Runs checkpointed before the graph kept these (block version, inputs, times, the ``reviews``
list) still export: inputs are recomputed with the same selection rule the graph uses, the
version comes from the Data Catalogue, and times and reviews are read from the checkpoint
history (each checkpoint's creation time; each ``update`` checkpoint that set a decision).
"""

from typing import Any

from edp_catalogue.lineage import BlockRun, Review, RunLineage
from edp_contracts import Artifact
from edp_orchestrator.graph import INPUT, Orchestrator, _select_inputs


def run_lineage(orch: Orchestrator, run_id: str) -> RunLineage:
    config = Orchestrator._config(run_id)
    values: dict[str, Any] = orch.app.get_state(config).values or {}
    status = orch.status(run_id)
    results: list[dict[str, Any]] = values.get("results") or []
    reviews: list[dict[str, Any]] = list(values.get("reviews") or [])

    passed_review = [
        i
        for i, r in enumerate(results)
        if r.get("status") == "needs_review"
        and not (i == len(results) - 1 and status.state == "awaiting_review")
    ]
    needs_history = any("completed" not in r for r in results) or (passed_review and not reviews)
    times: dict[int, tuple[str | None, str | None]] = {}
    if needs_history:
        times, old_reviews = _from_history(orch, run_id)
        reviews = reviews or old_reviews

    artifacts: list[dict[str, Any]] = values.get("artifacts") or []
    versions = {rec.block: rec.block_version for rec in orch.catalogue.by_run(run_id)}
    current = {b.name: b for b in orch.blocks}
    blocks: list[BlockRun] = []
    for i, r in enumerate(results):
        name = r.get("block", "")
        started, completed = r.get("started"), r.get("completed")
        if completed is None:
            started, completed = times.get(i, (None, None))
        inputs = r.get("inputs")
        if inputs is None and name in current:
            done = {x.get("block") for x in results[:i]}
            avail = [a for a in artifacts if a.get("block") == INPUT or a.get("block") in done]
            inputs = [a.uri for a in _select_inputs(avail, current[name].accepts)]
        version = (
            r.get("version") or versions.get(name) or (current[name].version if name in current else None)
        )
        blocks.append(
            BlockRun(
                block=name,
                version=version,
                status=r.get("status", ""),
                started=started,
                completed=completed,
                inputs=inputs or [],
                flags=r.get("flags") or [],
                model_calls=BlockRun.model_calls_of(r.get("metrics")),
                review=_review_of(i, r, results, reviews, status.state),
            )
        )
    uploads = [Artifact.model_validate(a["artifact"]) for a in artifacts if a.get("block") == INPUT]
    return RunLineage(run_id=run_id, state=status.state, inputs=uploads, blocks=blocks)


def _review_of(
    i: int, result: dict[str, Any], results: list[dict[str, Any]], reviews: list[dict[str, Any]], state: str
) -> Review | None:
    if result.get("status") != "needs_review":
        return None
    if i == len(results) - 1 and state == "awaiting_review":
        return Review(decision="pending")
    # Each block runs once per run, so its review is the last one recorded for it.
    mine = [r for r in reviews if r.get("block") == result.get("block")]
    if not mine:
        return None
    last = mine[-1]
    return Review(decision=last.get("decision", ""), reviewer=last.get("reviewer"), at=last.get("at"))


def _from_history(
    orch: Orchestrator, run_id: str
) -> tuple[dict[int, tuple[str | None, str | None]], list[dict[str, Any]]]:
    """Block times and review decisions read from the checkpoint history (oldest first).

    A block's end time is the creation time of the first checkpoint that holds its result; its
    start time is the creation time of the checkpoint before that one."""
    snaps = list(orch.app.get_state_history(Orchestrator._config(run_id)))[::-1]
    return history_times_and_reviews(
        [(s.created_at, (s.metadata or {}).get("source"), s.values or {}) for s in snaps]
    )


def history_times_and_reviews(
    snaps: list[tuple[str | None, str | None, dict[str, Any]]],
) -> tuple[dict[int, tuple[str | None, str | None]], list[dict[str, Any]]]:
    """``snaps``: (created_at, metadata source, values) per checkpoint, oldest first."""
    times: dict[int, tuple[str | None, str | None]] = {}
    reviews: list[dict[str, Any]] = []
    seen = 0
    previous: str | None = None
    for created, source, values in snaps:
        results = values.get("results") or []
        for k in range(seen, len(results)):
            times[k] = (previous, created)
        seen = max(seen, len(results))
        decision = values.get("decision")
        if source == "update" and decision and results:
            reviews.append(
                {
                    "block": results[-1].get("block"),
                    "decision": decision.get("decision"),
                    "reviewer": decision.get("reviewer"),
                    "at": created,
                }
            )
        previous = created
    return times, reviews
