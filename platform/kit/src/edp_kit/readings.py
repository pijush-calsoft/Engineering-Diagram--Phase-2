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

Features can be corrected too (``parse_feature_edits``, ``apply_feature_edits``): a feature that was
missed is added, one read in error is removed, and one read as the wrong type is changed. Each edit is
a dict in the drawing's units:

- ``{"action": "add", "type": "hole", "values": {"diameter": 22, "x": 55, "y": 55}, "handles": ["1F"]}``
- ``{"action": "remove", "id": "hole3"}``
- ``{"action": "retype", "id": "hole3", "type": "slot", "values": {"length": 60, "width": 22}}``

A correction says the drawing was read wrongly, so an added feature names the drawing entities that
show it (``handles``) and keeps them as its source; a changed one keeps the source it was read from.
A removed feature stays in the graph, marked ``removed`` with who and when, so the report and the
audit trail can name it; its parameters are dropped, and later blocks skip it (``live_features``).
"""

import math
import re
from typing import Any

from edp_contracts.artifacts.design_graph import DesignEdge, DesignGraph, DesignNode
from edp_contracts.block import SourceLocator

REVIEW_PARAM = "review_readings"
LOW_CONFIDENCE = 0.9  # readings below this are marked for a closer look (recognise.CONFIDENCE)
# Feature types a reviewer can add or change to, with the values each needs: the ones the plate and
# bracket templates build (edp_b4_generation.templates). Positions are from the plan view's datum corner.
FEATURE_VALUES: dict[str, tuple[str, ...]] = {"hole": ("diameter", "x", "y"), "slot": ("length", "width")}
POSITIONS = frozenset({"x", "y"})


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


# --- features -----------------------------------------------------------------------------------


def is_removed(node: DesignNode) -> bool:
    return node.kind == "feature" and bool(node.attributes.get("removed"))


def live_features(graph: DesignGraph) -> list[DesignNode]:
    """The features later blocks build from: those a reviewer has not removed."""
    return [n for n in graph.nodes if n.kind == "feature" and not is_removed(n)]


def _values(ftype: str, raw: Any, where: str) -> dict[str, float]:
    names = FEATURE_VALUES[ftype]
    if not isinstance(raw, dict) or set(raw) != set(names):
        raise CorrectionError(f"{where}: a {ftype} needs {', '.join(names)}")
    out: dict[str, float] = {}
    for name in names:
        v = raw[name]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise CorrectionError(f"{where}: {name} {v!r} is not a number")
        if v < 0 or (v == 0 and name not in POSITIONS):
            raise CorrectionError(
                f"{where}: {name} {v!r} must be " + ("0 or more" if name in POSITIONS else "a positive size")
            )
        out[name] = float(v)
    if ftype == "slot" and out["length"] <= out["width"]:
        raise CorrectionError(f"{where}: a slot's length must be more than its width")
    return out


def parse_feature_edits(
    graph: DesignGraph, raw: Any, handles: set[str] | None = None
) -> list[dict[str, Any]]:
    """Validated feature edits for ``graph``; ``CorrectionError`` when invalid.

    ``handles`` are the drawing's entity handles; when given, an added feature must name some of them.
    A handle already read as a feature that stays cannot be added again: correct that feature instead."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise CorrectionError("feature edits must be a list")
    features = {n.id: n for n in live_features(graph)}
    out: list[dict[str, Any]] = []
    touched: set[str] = set()
    for k, e in enumerate(raw):
        where = f"feature edit {k + 1}"
        if not isinstance(e, dict) or e.get("action") not in ("add", "remove", "retype"):
            raise CorrectionError(f"{where}: action must be add, remove or retype")
        action = e["action"]
        if action in ("remove", "retype"):
            fid = e.get("id")
            if fid not in features:
                raise CorrectionError(f"{where}: {fid!r} is not a feature read from this drawing")
            if fid in touched:
                raise CorrectionError(f"{where}: {fid} is changed twice")
            touched.add(fid)
            if action == "remove":
                out.append({"action": "remove", "id": fid})
                continue
            ftype = e.get("type")
            if ftype not in FEATURE_VALUES:
                raise CorrectionError(f"{where}: type must be one of {', '.join(FEATURE_VALUES)}")
            if ftype == features[fid].feature_type:
                raise CorrectionError(f"{where}: {fid} is already a {ftype}")
            out.append(
                {
                    "action": "retype",
                    "id": fid,
                    "type": ftype,
                    "values": _values(ftype, e.get("values"), where),
                }
            )
            continue
        ftype = e.get("type")
        if ftype not in FEATURE_VALUES:
            raise CorrectionError(f"{where}: type must be one of {', '.join(FEATURE_VALUES)}")
        picked = e.get("handles")
        if not isinstance(picked, list) or not picked or not all(isinstance(h, str) and h for h in picked):
            raise CorrectionError(f"{where}: pick the drawing entities that show the {ftype}")
        if handles is not None and (unknown := [h for h in picked if h not in handles]):
            raise CorrectionError(f"{where}: {', '.join(unknown)} is not an entity of this drawing")
        out.append(
            {
                "action": "add",
                "type": ftype,
                "values": _values(ftype, e.get("values"), where),
                "handles": list(dict.fromkeys(picked)),
            }
        )
    gone = {e["id"] for e in out if e["action"] != "add"}
    for e in out:
        if e["action"] != "add":
            continue
        for fid, f in features.items():
            if fid not in gone and set(e["handles"]) & {s.handle for s in f.sources if s.handle}:
                raise CorrectionError(
                    f"{', '.join(e['handles'])} is already read as {fid}: correct or change {fid} instead"
                )
    return out


def check_corrections_kept(
    graph: DesignGraph, corrections: dict[str, float], edits: list[dict[str, Any]]
) -> None:
    """A value cannot be corrected on a feature that the same review removes or changes."""
    owner = {e.target: e.source for e in graph.edges if e.relation == "has_parameter"}
    gone = {e["id"] for e in edits if e["action"] != "add"}
    for node_id in corrections:
        if owner.get(node_id) in gone:
            raise CorrectionError(f"{node_id}: {owner[node_id]} is removed or changed in this review")


def _units(graph: DesignGraph) -> tuple[str | None, float | None]:
    """The drawing's unit and mm per unit, from a parameter read with both."""
    for n in graph.nodes:
        a = n.attributes
        v, mm = a.get("value"), a.get("value_mm")
        if n.kind == "parameter" and isinstance(v, (int, float)) and v and isinstance(mm, (int, float)):
            return a.get("unit"), mm / v
    return None, None


def _next_id(graph: DesignGraph, ftype: str) -> str:
    pat = re.compile(rf"^{ftype}(\d+)$")
    used = [int(m.group(1)) for n in graph.nodes if (m := pat.match(n.id))]
    return f"{ftype}{max(used, default=0) + 1}"


def apply_feature_edits(
    graph: DesignGraph,
    edits: list[dict[str, Any]],
    reviewer: str,
    at: str,
    locators: dict[str, SourceLocator] | None = None,
) -> DesignGraph:
    """A copy of ``graph`` with ``edits`` (from ``parse_feature_edits``) applied.

    ``locators`` maps drawing handles to their locators, for the features a reviewer added."""
    out = graph.model_copy(deep=True)
    unit, scale = _units(out)
    locators = locators or {}

    def drop(fid: str, **marks: Any) -> DesignNode:
        node = next(n for n in out.nodes if n.id == fid)
        params = {e.target for e in out.edges if e.source == fid and e.relation == "has_parameter"}
        kept = {n.attributes.get("name"): n.attributes.get("value") for n in out.nodes if n.id in params}
        node.attributes.update(removed=True, removed_by=reviewer, removed_at=at, removed_values=kept, **marks)
        out.nodes = [n for n in out.nodes if n.id not in params]
        out.edges = [e for e in out.edges if e.source not in params and e.target not in params]
        return node

    def add(ftype: str, values: dict[str, float], sources: list[SourceLocator], **marks: Any) -> str:
        fid = _next_id(out, ftype)
        sources = [s.model_copy(update={"confidence": 1.0}) for s in sources]
        out.nodes.append(
            DesignNode(
                id=fid,
                kind="feature",
                feature_type=ftype,
                attributes={"association": "reviewed", "added_by": reviewer, "added_at": at, **marks},
                sources=sources,
            )
        )
        for name in FEATURE_VALUES[ftype]:
            v = values[name]
            out.nodes.append(
                DesignNode(
                    id=f"{fid}.{name}",
                    kind="parameter",
                    attributes={
                        "name": name,
                        "value": v,
                        "unit": unit,
                        "value_mm": v * scale if scale is not None else None,
                        "association": "reviewed",
                        "confidence": 1.0,
                        "dimensions": [],
                        "added_by": reviewer,
                        "added_at": at,
                    },
                    sources=sources,
                )
            )
            out.edges.append(DesignEdge(source=fid, target=f"{fid}.{name}", relation="has_parameter"))
        return fid

    for e in edits:
        if e["action"] == "remove":
            drop(e["id"])
        elif e["action"] == "retype":
            old = next(n for n in out.nodes if n.id == e["id"])
            was = old.feature_type
            fid = add(e["type"], e["values"], list(old.sources), retyped_from=e["id"], retyped_from_type=was)
            drop(e["id"], retyped_to=fid)
        else:
            missing = [h for h in e["handles"] if h not in locators]
            if missing:
                raise CorrectionError(f"{', '.join(missing)}: no locator on this drawing")
            add(e["type"], e["values"], [locators[h] for h in e["handles"]])
    return DesignGraph.model_validate(out.model_dump())


def feature_changes(graph: DesignGraph) -> list[dict[str, Any]]:
    """What a reviewer did to the features, in graph order: added, removed or changed (retyped)."""
    out: list[dict[str, Any]] = []
    for n in graph.nodes:
        a = n.attributes
        if n.kind != "feature":
            continue
        if a.get("removed") and not a.get("retyped_to"):
            out.append(
                {"change": "removed", "id": n.id, "type": n.feature_type, "by": a.get("removed_by", "")}
            )
        elif a.get("retyped_from"):
            out.append(
                {
                    "change": "retyped",
                    "id": n.id,
                    "type": n.feature_type,
                    "from": a["retyped_from"],
                    "from_type": a.get("retyped_from_type"),
                    "by": a.get("added_by", ""),
                }
            )
        elif a.get("added_by"):
            out.append({"change": "added", "id": n.id, "type": n.feature_type, "by": a.get("added_by", "")})
    return out
