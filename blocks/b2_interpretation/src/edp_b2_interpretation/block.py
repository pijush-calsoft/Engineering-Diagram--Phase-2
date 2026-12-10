"""Block 2, Interpretation, as a plug-in (plan §3, Phase 3): geometry in, design graph out."""

import os
from pathlib import Path

from edp_b2_interpretation.graph import interpret
from edp_contracts import Artifact, BlockRequest, BlockResult, Flag
from edp_contracts.artifacts.design_graph import SCHEMA_VERSION, DesignGraph
from edp_contracts.artifacts.geometry import Geometry
from edp_kit import (
    ArtifactStore,
    CorrectionError,
    apply_corrections,
    apply_feature_edits,
    confidence_by_feature,
    parse_corrections,
    parse_feature_edits,
    wants_review,
)
from edp_kit.readings import LOW_CONFIDENCE


class Interpretation:
    name = "b2_interpretation"
    version = "0.1.0"
    accepts = {"geometry"}
    produces = {"design_graph"}

    def __init__(self, store: ArtifactStore | None = None) -> None:
        self._store = store

    @property
    def store(self) -> ArtifactStore:
        if self._store is None:
            from edp_fabric import FabricStore  # entry-point loading: local Fabric (ADR-0008)

            data_dir = os.environ.get("EDP_DATA_DIR")
            if not data_dir:
                raise RuntimeError(
                    "Interpretation needs a store, or EDP_DATA_DIR set to the local data folder"
                )
            self._store = FabricStore(Path(data_dir) / "fabric")
        return self._store

    def run(self, req: BlockRequest) -> BlockResult:
        outputs: list[Artifact] = []
        flags: list[Flag] = []
        metrics: dict[str, object] = {}
        for i, art in enumerate(req.inputs):
            geometry = Geometry.model_validate_json(self.store.read(art.uri))
            graph, graph_flags, m = interpret(geometry)
            graph, carried = _carry(graph, req.params.get("corrections"))
            graph_flags.extend(carried)
            graph, carried = _carry_features(graph, geometry, req.params.get("feature_edits"))
            graph_flags.extend(carried)
            uri = self.store.write(
                req.run_id, self.name, f"design_graph-{i}.json", graph.model_dump_json().encode()
            )
            outputs.append(
                Artifact(kind="design_graph", uri=uri, schema_version=SCHEMA_VERSION, sources=art.sources)
            )
            flags.extend(graph_flags)
            m["confidence"] = confidence_by_feature(graph)
            metrics[art.uri] = m
            if wants_review(req.params) and any(n.kind == "parameter" for n in graph.nodes):
                params = [n for n in graph.nodes if n.kind == "parameter"]
                low = sum(1 for n in params if (n.attributes.get("confidence") or 1.0) < LOW_CONFIDENCE)
                flags.append(
                    Flag(
                        code="READING_REVIEW",
                        severity="review",
                        message=f"{len(params)} readings to confirm before the model is built"
                        + (f", {low} below {LOW_CONFIDENCE:g} confidence" if low else ""),
                    )
                )
        # Plan principle 3: low-confidence flags go to the Knowledge Graph for corroboration
        # first (block 3), and to a person only if still unresolved. Other review flags
        # (contradictions, features outside the part, unknown units) stop here.
        review = any(f.severity in ("review", "block") and f.code != "LOW_CONFIDENCE" for f in flags)
        return BlockResult(
            run_id=req.run_id,
            status="needs_review" if review else "ok",
            outputs=outputs,
            flags=flags,
            metrics=metrics,
        )


def _carry(graph: DesignGraph, raw: object) -> tuple[DesignGraph, list[Flag]]:
    """Apply corrections a reviewer made on the run this one was started from (edp_kit.readings).

    ``raw`` maps parameter ids to ``{"value", "by", "at"}``. A correction that no longer fits the
    graph (the drawing was read differently) is not applied, and a person is asked to look."""
    if not raw:
        return graph, []
    if not isinstance(raw, dict):
        return graph, [
            Flag(code="BAD_CORRECTION", severity="review", message="corrections are not a mapping")
        ]
    flags: list[Flag] = []
    for node_id, c in raw.items():
        try:
            value = c["value"] if isinstance(c, dict) else c
            changes = parse_corrections(graph, {node_id: value})
        except (CorrectionError, KeyError) as exc:
            flags.append(Flag(code="BAD_CORRECTION", severity="review", message=f"not applied: {exc}"))
            continue
        if changes:
            by = str(c.get("by", "")) if isinstance(c, dict) else ""
            at = str(c.get("at", "")) if isinstance(c, dict) else ""
            graph = apply_corrections(graph, changes, by, at)
            node = next(n for n in graph.nodes if n.id == node_id)
            flags.append(
                Flag(
                    code="READING_CORRECTED",
                    severity="info",
                    target=node.sources[0] if node.sources else None,
                    message=f"{node_id} {node.attributes['value']:g} as corrected at the reading review"
                    f"{' by ' + by if by else ''}; read as {node.attributes['corrected_from']:g}",
                )
            )
    return graph, flags


_DONE = {"add": "added", "remove": "removed", "retype": "changed"}


def _carry_features(graph: DesignGraph, geometry: Geometry, raw: object) -> tuple[DesignGraph, list[Flag]]:
    """Apply feature edits a reviewer made on the run this one was started from (edp_kit.readings).

    ``raw`` is a list of edits, each with ``by`` and ``at``. One that no longer fits the graph (the
    drawing was read differently) is not applied, and a person is asked to look."""
    if not raw:
        return graph, []
    if not isinstance(raw, list):
        return graph, [Flag(code="BAD_CORRECTION", severity="review", message="feature edits are not a list")]
    locators = {e.locator.handle: e.locator for e in geometry.entities if e.locator.handle}
    flags: list[Flag] = []
    for edit in raw:
        by = str(edit.get("by", "")) if isinstance(edit, dict) else ""
        at = str(edit.get("at", "")) if isinstance(edit, dict) else ""
        try:
            edits = parse_feature_edits(graph, [edit], set(locators))
            before = {n.id for n in graph.nodes}
            graph = apply_feature_edits(graph, edits, by, at, locators)
        except CorrectionError as exc:
            flags.append(Flag(code="BAD_CORRECTION", severity="review", message=f"not applied: {exc}"))
            continue
        e = edits[0]
        new = next((n for n in graph.nodes if n.id not in before and n.kind == "feature"), None)
        if e["action"] == "remove":
            what = f"{e['id']} removed"
        elif e["action"] == "retype":
            what = f"{e['id']} changed to {new.id if new else e['type']}"
        else:
            what = f"{new.id if new else e['type']} added"
        target = (new.sources[0] if new and new.sources else None) or next(
            (n.sources[0] for n in graph.nodes if n.id == e.get("id") and n.sources), None
        )
        flags.append(
            Flag(
                code="READING_FEATURE_" + _DONE[e["action"]].upper(),
                severity="info",
                target=target,
                message=f"{what} at the reading review{' by ' + by if by else ''}",
            )
        )
    return graph, flags
