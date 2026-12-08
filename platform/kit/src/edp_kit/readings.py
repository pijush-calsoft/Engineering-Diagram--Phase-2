"""Reading review: a person confirms or corrects what block 2 read before a model is built (deck SD-2).

The deck's design assistant reads a drawing and "a person confirms it first" (slides 19, 70): each
reading is shown with its confidence and its place on the drawing, and a correction "adds a line to
the spec; the source drawing is never changed". Here a run asks for the review with the parameter
``{"review_readings": true}``; block 2 then stops with ``READING_REVIEW``. The reviewer approves,
optionally with corrections, ``{node_id: value}`` in the drawing's units.

``apply_corrections`` returns a new design graph. Block 2's own output stays in the store as read;
the reviewed graph replaces it as the input of blocks 3 to 8, and every corrected parameter keeps
what was read beside the new value, who changed it and when:

``attributes = {..., "value": 32.0, "value_mm": 32.0, "association": "reviewed", "confidence": 1.0,
"corrected_from": 30.0, "corrected_from_mm": 30.0, "corrected_by": "design lead", "corrected_at": ...}``

A correction says the drawing was read wrongly; an override (``edp_kit.overrides``) says the design
changes and the drawing must be revised. The report words them differently.
"""

import math
from typing import Any

from edp_contracts.artifacts.design_graph import DesignGraph

REVIEW_PARAM = "review_readings"
LOW_CONFIDENCE = 0.9  # readings below this are marked for a closer look (recognise.CONFIDENCE)


class CorrectionError(ValueError):
    """A correction names a node that is not a parameter, or holds a value that is not a size."""


def wants_review(params: dict[str, Any]) -> bool:
    return params.get(REVIEW_PARAM) is True


def parse_corrections(graph: DesignGraph, raw: Any) -> dict[str, float]:
    """Validated corrections for ``graph``; ``CorrectionError`` when invalid. Unchanged values are dropped."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise CorrectionError("corrections must map parameter ids to values")
    nodes = {n.id: n for n in graph.nodes}
    out: dict[str, float] = {}
    for node_id, value in raw.items():
        node = nodes.get(node_id)
        if node is None or node.kind != "parameter":
            raise CorrectionError(f"{node_id!r} is not a parameter read from this drawing")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CorrectionError(f"{node_id}: {value!r} is not a number")
        if not math.isfinite(value) or value <= 0:
            raise CorrectionError(f"{node_id}: {value!r} must be a positive size")
        if float(value) != float(node.attributes.get("value", math.nan)):
            out[node_id] = float(value)
    return out


def apply_corrections(
    graph: DesignGraph, corrections: dict[str, float], reviewer: str, at: str
) -> DesignGraph:
    """A copy of ``graph`` with each corrected parameter set to its new value (drawing units).

    ``value_mm`` is scaled by the parameter's own mm-per-unit factor, so a drawing in inches stays
    consistent; a parameter without units keeps ``value_mm`` unset."""
    out = graph.model_copy(deep=True)
    for node in out.nodes:
        if node.id not in corrections:
            continue
        a = node.attributes
        new = corrections[node.id]
        old, old_mm = a.get("value"), a.get("value_mm")
        scale = (old_mm / old) if isinstance(old_mm, (int, float)) and old else None
        a["corrected_from"] = old
        a["corrected_from_mm"] = old_mm
        a["corrected_association"] = a.get("association")
        a["corrected_by"] = reviewer
        a["corrected_at"] = at
        a["value"] = new
        a["value_mm"] = new * scale if scale is not None else None
        a["association"] = "reviewed"
        a["confidence"] = 1.0
        node.sources = [s.model_copy(update={"confidence": 1.0}) for s in node.sources]
    return out


def corrected(graph: DesignGraph) -> list[str]:
    """Ids of the parameters a reviewer corrected, in graph order."""
    return [n.id for n in graph.nodes if n.kind == "parameter" and "corrected_from" in n.attributes]


def confidence_by_feature(graph: DesignGraph) -> dict[str, dict[str, float | int]]:
    """Per feature (and ``part`` for overall dimensions): readings, lowest and mean confidence."""
    owner = {e.target: e.source for e in graph.edges if e.relation == "has_parameter"}
    groups: dict[str, list[float]] = {}
    for n in graph.nodes:
        if n.kind != "parameter":
            continue
        conf = n.attributes.get("confidence")
        if conf is None:  # part-level dimensions are measured, not inferred
            conf = 1.0
        groups.setdefault(owner.get(n.id, "part"), []).append(float(conf))
    return {
        k: {"readings": len(v), "min": min(v), "mean": round(sum(v) / len(v), 4)} for k, v in groups.items()
    }
