"""Element-level lineage export: JSONL records and OpenLineage run events (plan Phase 6 Audit task 1).

AC-P6-05: the export carries, for every output item, the output item, its source locators, the
block and its version, the model used, the prompt version and the reviewer (acceptance-criteria.md
§7; plan §2.1 C to O5). The export method itself is not in plan §7 (TBD-AC-12); this module is the
proposed method.

**Records** (``lineage_records``), one per output item, in pipeline order:

- one ``artifact`` record per catalogued artifact (artifact-level locators, as registered);
- one record per element of the artifact's JSON payload, when the payload can be read:

  ======================  ==============================================================
  artifact kind           elements (``item_kind``)
  ======================  ==============================================================
  ``geometry``            title-block fields, solids; drawing entities only on request
                          (``entities=True``), because a drawing has hundreds to
                          thousands and each entity's locator is the entity itself
  ``design_graph``        nodes (edges carry no locators; they join nodes)
  ``cad_script``          script parameters
  ``solver_runs``         solver runs (load-case row and material row)
  ``margins``             margins (governing location and load-case row)
  ``envelope``            envelopes, design variables, DoE points, boundaries; the curve is
                          predicted from the surrogate and is counted, not listed
  ``report``              numeric claims (resolved through ``run_store_ref``) and sections
                          (the claims they cite)
  any other JSON kind     each top-level list of objects
  ======================  ==============================================================

  An element's ``sources`` are its own locators (``source_level: "element"``); an element with
  none inherits from what it points at or sits in (``"inherited"``: a report claim's Run Store
  target, an envelope point's envelope); failing both, the artifact's locators (``"artifact"``).
  So every record keeps a source locator whenever its artifact has one (plan principle 1).

- ``model_calls`` comes from ``BlockResult.metrics["model_calls"]``, the convention every block
  that calls a model follows: ``[{"purpose", "model", "prompt_version", "data_class"}]``. Empty when
  the block called no model.
- ``review`` is the reviewer's decision when the block stopped for review: ``approve`` or
  ``reject`` with the reviewer, or ``pending`` while the run waits.

**OpenLineage** (``openlineage_events``): RunEvent JSON shaped after the OpenLineage 2-0-2 spec,
written by hand because the ``openlineage-python`` client is not installed. One START and one
COMPLETE event per block run (job namespace ``edp``, job name = block name), inputs and outputs
named by artifact URI, and a parent run facet pointing at the pipeline run (job ``pipeline``),
which gets its own START and, once finished, COMPLETE (or ABORT when a reviewer rejected it).
Nothing is sent to Marquez: there is no Marquez in the POC (ADR-0008, OD-21).
"""

import json
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel

from edp_catalogue.catalogue import ArtifactRecord, Catalogue
from edp_contracts import Artifact

EXPORT_VERSION = "0.1.0"  # version of this record shape (starting value, not a plan value)
OPENLINEAGE_SCHEMA = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"
PARENT_FACET_SCHEMA = "https://openlineage.io/spec/facets/1-0-1/ParentRunFacet.json#/$defs/ParentRunFacet"
# Identifiers chosen for this export: starting values, not plan values (OD-70). The plan names
# OpenLineage and Marquez (§2.1, Phase 1) but no namespace, job names or producer. No EDP schema is
# hosted, so the producer and the custom facet's schema URL are URNs, not links.
PRODUCER = "urn:edp:catalogue:lineage-export:" + EXPORT_VERSION
EDP_FACET_SCHEMA = "urn:edp:openlineage:facet:edp_block:" + EXPORT_VERSION
NAMESPACE = "edp"  # job namespace
PIPELINE_JOB = "pipeline"  # job name of the whole run; block runs use the block name
_UUID_NS = uuid.uuid5(uuid.NAMESPACE_URL, "urn:edp:run")

Reader = Callable[[str], bytes | None]


class ModelCall(BaseModel):
    """One entry of ``BlockResult.metrics["model_calls"]``."""

    purpose: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    data_class: str | None = None


class Review(BaseModel):
    decision: str  # "approve", "reject" or "pending"
    reviewer: str | None = None
    at: str | None = None  # ISO 8601, UTC


class BlockRun(BaseModel):
    """What the orchestrator knows about one block's run within a pipeline run."""

    block: str
    version: str | None = None
    status: str
    started: str | None = None  # ISO 8601, UTC
    completed: str | None = None
    inputs: list[str] = []  # URIs of the artifacts the block read
    flags: list[dict[str, Any]] = []
    model_calls: list[ModelCall] = []
    review: Review | None = None

    @staticmethod
    def model_calls_of(metrics: dict[str, Any] | None) -> list[ModelCall]:
        """Read the shared ``metrics["model_calls"]`` convention; anything else is ignored."""
        raw = (metrics or {}).get("model_calls") or []
        if not isinstance(raw, list):
            return []
        return [ModelCall.model_validate(c) for c in raw if isinstance(c, dict)]


class RunLineage(BaseModel):
    run_id: str
    state: str  # orchestrator run state: completed, awaiting_review, stopped, rejected
    inputs: list[Artifact] = []  # the run's uploaded files
    blocks: list[BlockRun] = []


# --- JSONL records --------------------------------------------------------------------------------


def lineage_records(
    catalogue: Catalogue, run: RunLineage, read: Reader | None = None, entities: bool = False
) -> list[dict[str, Any]]:
    """One record per output item of the run (see the module docstring)."""
    by_block = {b.block: b for b in run.blocks}
    out: list[dict[str, Any]] = []
    for rec in catalogue.by_run(run.run_id):
        block_run = by_block.get(rec.block)
        payload = _payload(rec.artifact, read)
        elements, omitted = (
            _elements(rec.artifact.kind, payload, entities) if payload is not None else ([], {})
        )
        base = _base(run.run_id, rec, block_run)
        out.append(
            {
                **base,
                "item_id": rec.id,
                "pointer": "",
                "item_kind": "artifact",
                "label": rec.artifact.kind,
                "sources": _dump(rec.artifact.sources),
                "source_level": "artifact",
                "elements": len(elements),
                "elements_not_listed": omitted,
                "payload_read": payload is not None,
            }
        )
        for el in _resolve(elements, rec.artifact.kind, payload, catalogue, run.run_id, read):
            sources, level = el["sources"], el["level"]
            if not sources:
                sources, level = _dump(rec.artifact.sources), "artifact"
            row = {
                **base,
                "item_id": f"{rec.id}#{el['pointer']}",
                "pointer": el["pointer"],
                "item_kind": f"{rec.artifact.kind}.{el['kind']}",
                "label": el["label"],
                "sources": sources,
                "source_level": level,
            }
            if el.get("ref"):
                row["run_store_ref"] = el["ref"]
            out.append(row)
    return out


def to_jsonl(records: Iterable[dict[str, Any]]) -> str:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in records)


def _base(run_id: str, rec: ArtifactRecord, block_run: BlockRun | None) -> dict[str, Any]:
    return {
        "export_version": EXPORT_VERSION,
        "run_id": run_id,
        "artifact_id": rec.id,
        "artifact_kind": rec.artifact.kind,
        "artifact_uri": rec.artifact.uri,
        "schema_version": rec.artifact.schema_version,
        "block": rec.block,
        "block_version": rec.block_version,
        "block_status": block_run.status if block_run else None,
        "model_calls": [c.model_dump() for c in block_run.model_calls] if block_run else [],
        "review": block_run.review.model_dump() if block_run and block_run.review else None,
    }


def _payload(artifact: Artifact, read: Reader | None) -> Any:
    """The artifact's JSON payload, or None (binary files, stub and skipped outputs, unreadable)."""
    if read is None or artifact.schema_version in ("file", "stub", "skipped"):
        return None
    try:
        data = read(artifact.uri)
        return json.loads(data) if data is not None else None
    except (OSError, ValueError, KeyError):
        return None


def _dump(sources: Iterable[Any]) -> list[dict[str, Any]]:
    return [json.loads(s.model_dump_json()) for s in sources]


def _is_locator(x: Any) -> bool:
    return isinstance(x, dict) and "file_id" in x and "version" in x and "confidence" in x


def _locators(node: Any) -> list[dict[str, Any]]:
    """Every source locator inside ``node``, in document order, without repeats."""
    found: list[dict[str, Any]] = []

    def walk(x: Any) -> None:
        if _is_locator(x):
            if x not in found:
                found.append(x)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(node)
    return found


def _esc(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")


def _get(doc: Any, pointer: str) -> Any:
    node = doc
    for raw in [p for p in pointer.split("/") if p]:
        part = raw.replace("~1", "/").replace("~0", "~")
        node = node[int(part)] if isinstance(node, list) else node[part]
    return node


def _items(doc: Any, pointer: str) -> list[tuple[str, Any]]:
    """(pointer, value) for each entry of the list or object at ``pointer``; [] when absent."""
    try:
        node = _get(doc, pointer)
    except (KeyError, IndexError, ValueError, TypeError):
        return []
    if isinstance(node, list):
        return [(f"{pointer}/{i}", v) for i, v in enumerate(node) if isinstance(v, dict)]
    if isinstance(node, dict):
        return [(f"{pointer}/{_esc(k)}", v) for k, v in node.items() if isinstance(v, dict)]
    return []


def _el(pointer: str, kind: str, label: Any, node: Any, inherit: Any = None) -> dict[str, Any]:
    own = _locators(node)
    if own:
        return {"pointer": pointer, "kind": kind, "label": str(label), "sources": own, "level": "element"}
    inherited = _locators(inherit) if inherit is not None else []
    return {"pointer": pointer, "kind": kind, "label": str(label), "sources": inherited, "level": "inherited"}


def _elements(kind: str, doc: Any, entities: bool) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Elements of a payload and the counts of what is deliberately not listed."""
    els: list[dict[str, Any]] = []
    omitted: dict[str, int] = {}
    if not isinstance(doc, dict):
        return els, omitted
    if kind == "geometry":
        for p, v in _items(doc, "/title_block"):
            els.append(_el(p, "title_block_field", p.rsplit("/", 1)[1], v))
        for p, v in _items(doc, "/solids"):
            els.append(_el(p, "solid", p, v))
        ents = _items(doc, "/entities")
        if entities:
            els.extend(_el(p, "entity", v.get("kind"), v) for p, v in ents)
        elif ents:
            omitted["entities"] = len(ents)
    elif kind == "design_graph":
        els.extend(_el(p, "node", v.get("id"), v) for p, v in _items(doc, "/nodes"))
    elif kind == "cad_script":
        els.extend(_el(p, "parameter", v.get("name"), v) for p, v in _items(doc, "/parameters"))
    elif kind == "solver_runs":
        els.extend(_el(p, "solver_run", v.get("solver_run_id"), v) for p, v in _items(doc, "/runs"))
    elif kind == "margins":
        for p, v in _items(doc, "/margins"):
            els.append(_el(p, "margin", f"{v.get('load_case_id')}:{v.get('quantity')}", v))
    elif kind == "envelope":
        for p, env in _items(doc, "/envelopes"):
            row = {"load_case_row": env.get("load_case_row")}
            variables = {v.get("name"): v for _, v in _items(env, "/variables")}
            els.append(
                _el(p, "envelope", env.get("load_case_id"), {**row, "variables": env.get("variables")})
            )
            for vp, var in _items(doc, f"{p}/variables"):
                els.append(_el(vp, "variable", var.get("name"), var, inherit=row))
            for dp, point in _items(doc, f"{p}/points"):
                els.append(_el(dp, "doe_point", point.get("solver_run_id"), point, inherit=env))
            for bp, bound in _items(doc, f"{p}/boundaries"):
                var = variables.get(bound.get("variable"), {})
                els.append(_el(bp, "boundary", bound.get("variable"), bound, inherit=[row, var]))
            curve = _items(doc, f"{p}/curve")
            if curve:
                omitted[f"{p}/curve"] = len(curve)
    elif kind == "report":
        els.extend(
            {"pointer": p, "kind": "claim", "label": str(v.get("id")), "ref": v.get("run_store_ref")}
            for p, v in _items(doc, "/claims")
        )
        els.extend(
            {"pointer": p, "kind": "section", "label": str(v.get("key")), "cites": v.get("claim_ids") or []}
            for p, v in _items(doc, "/sections")
        )
    else:
        for key, value in doc.items():
            if isinstance(value, list):
                els.extend(_el(p, _esc(key), p, v) for p, v in _items(doc, f"/{_esc(key)}"))
    return els, omitted


def _resolve(
    els: list[dict[str, Any]],
    kind: str,
    doc: Any,
    catalogue: Catalogue,
    run_id: str,
    read: Reader | None,
) -> list[dict[str, Any]]:
    """Report claims and sections take their locators from what they cite; others pass through."""
    if kind != "report":
        return els
    claims: dict[str, list[dict[str, Any]]] = {}
    cache: dict[str, Any] = {}

    def documents(kind: str) -> Any:
        """The run's first readable artifact payload of ``kind``, read once per export."""
        if kind not in cache:
            cache[kind] = next(
                (
                    d
                    for rec in catalogue.by_run(run_id)
                    if rec.artifact.kind == kind and (d := _payload(rec.artifact, read)) is not None
                ),
                None,
            )
        return cache[kind]

    for el in els:
        if el["kind"] == "claim":
            el["sources"] = _run_store_sources(el.get("ref"), documents)
            el["level"] = "inherited"
            claims[el["label"]] = el["sources"]
    for el in els:
        if el["kind"] == "section":
            merged: list[dict[str, Any]] = []
            for cid in el.pop("cites"):
                merged.extend(s for s in claims.get(str(cid), []) if s not in merged)
            el["sources"], el["level"] = merged, "inherited"
    return els


# Run Store document name -> (artifact kind, pointer prefix) (block 8's Run Store, edp_b8_report.factcheck)
_RUN_STORE = {
    "margins": ("margins", ""),
    "solver_runs": ("solver_runs", ""),
    "design_graph": ("design_graph", ""),
    "envelope": ("envelope", ""),
    "title_block": ("geometry", "/title_block"),
}


def _run_store_sources(ref: str | None, documents: Callable[[str], Any]) -> list[dict[str, Any]]:
    """Locators of the nearest object around a Run Store reference (``<doc>:<JSON pointer>``).

    Documents that are not run artifacts (run parameters, domain-pack files) give none, so the
    claim falls back to the report's own locators."""
    if not ref or ":" not in ref:
        return []
    name, _, pointer = ref.partition(":")
    if name not in _RUN_STORE:
        return []
    kind, prefix = _RUN_STORE[name]
    doc = documents(kind)
    if doc is None:
        return []
    parts = [p for p in (prefix + pointer).split("/") if p]
    while parts:  # walk up from the cited value; stop before the document root
        try:
            found = _locators(_get(doc, "/" + "/".join(parts)))
        except (KeyError, IndexError, ValueError, TypeError):
            found = []
        if found:
            return found
        parts.pop()
    return []


# --- OpenLineage ----------------------------------------------------------------------------------


def run_uuid(run_id: str, block: str | None = None) -> str:
    """OpenLineage run ids must be UUIDs; EDP run ids are not, so a stable UUIDv5 is derived."""
    return str(uuid.uuid5(_UUID_NS, f"{run_id}/{block}" if block else run_id))


def dataset(uri: str) -> dict[str, Any]:
    """An OpenLineage dataset named by artifact URI: namespace ``scheme://authority``, name the path."""
    parts = urlsplit(uri)
    name = parts.path.lstrip("/")
    if parts.scheme and name:
        return {"namespace": f"{parts.scheme}://{parts.netloc}", "name": name, "facets": {}}
    if parts.scheme:  # no path: the authority is the name
        return {"namespace": f"{parts.scheme}://", "name": parts.netloc, "facets": {}}
    return {"namespace": "file", "name": uri, "facets": {}}


def openlineage_events(catalogue: Catalogue, run: RunLineage) -> list[dict[str, Any]]:
    """START and COMPLETE RunEvents per block run, inside a pipeline run (see the module docstring)."""
    outputs: dict[str, list[str]] = {}
    for rec in catalogue.by_run(run.run_id):
        outputs.setdefault(rec.block, []).append(rec.artifact.uri)
    parent = {
        "_producer": PRODUCER,
        "_schemaURL": PARENT_FACET_SCHEMA,
        "run": {"runId": run_uuid(run.run_id)},
        "job": {"namespace": NAMESPACE, "name": PIPELINE_JOB},
    }
    times = [t for b in run.blocks for t in (b.started, b.completed) if t]
    first = min(times) if times else _now()
    events: list[dict[str, Any]] = [
        _event("START", first, run_uuid(run.run_id), PIPELINE_JOB, [a.uri for a in run.inputs], [])
    ]
    for b in run.blocks:
        run_facets = {"parent": parent, "edp_block": _edp_facet(run.run_id, b)}
        rid = run_uuid(run.run_id, b.block)
        events.append(_event("START", b.started or first, rid, b.block, b.inputs, [], run_facets))
        events.append(
            _event(
                "COMPLETE",
                b.completed or b.started or first,
                rid,
                b.block,
                b.inputs,
                outputs.get(b.block, []),
                run_facets,
            )
        )
    end = {"completed": "COMPLETE", "rejected": "ABORT"}.get(run.state)
    if end:  # a run waiting for review or stopped mid-block is still open
        last = max(times) if times else first
        produced = [u for b in run.blocks for u in outputs.get(b.block, [])]
        events.append(
            _event(end, last, run_uuid(run.run_id), PIPELINE_JOB, [a.uri for a in run.inputs], produced)
        )
    return events


def _edp_facet(run_id: str, b: BlockRun) -> dict[str, Any]:
    return {
        "_producer": PRODUCER,
        "_schemaURL": EDP_FACET_SCHEMA,
        "edpRunId": run_id,
        "block": b.block,
        "version": b.version,
        "status": b.status,
        "modelCalls": [c.model_dump() for c in b.model_calls],
        "review": b.review.model_dump() if b.review else None,
    }


def _event(
    event_type: str,
    time: str,
    run_id: str,
    job: str,
    inputs: list[str],
    outputs: list[str],
    run_facets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "eventType": event_type,
        "eventTime": time,
        "run": {"runId": run_id, "facets": run_facets or {}},
        "job": {"namespace": NAMESPACE, "name": job, "facets": {}},
        "inputs": [dataset(u) for u in inputs],
        "outputs": [dataset(u) for u in outputs],
        "producer": PRODUCER,
        "schemaURL": OPENLINEAGE_SCHEMA,
    }


def _now() -> str:
    return datetime.now(UTC).isoformat()
