"""Element-level lineage export (plan Phase 6 Audit task 1; AC-P6-05)."""

import json
import uuid
from datetime import datetime

from edp_catalogue import Catalogue
from edp_catalogue.lineage import (
    NAMESPACE,
    OPENLINEAGE_SCHEMA,
    BlockRun,
    Review,
    RunLineage,
    dataset,
    lineage_records,
    openlineage_events,
    run_uuid,
    to_jsonl,
)
from edp_contracts import Artifact, SourceLocator


def loc(handle: str, file_id: str = "drw") -> dict:
    return json.loads(
        SourceLocator(file_id=file_id, version="c1", handle=handle, confidence=1.0).model_dump_json()
    )


DRAWING = SourceLocator(file_id="drw", version="c1", confidence=1.0)
DOCS = {
    "mem://geometry.json": {
        "entities": [{"kind": "line", "locator": loc("1A")}, {"kind": "circle", "locator": loc("1B")}],
        "title_block": {"material": {"value": "S355JR", "locator": loc("TB1")}, "scale": None},
        "solids": [],
    },
    "mem://design_graph.json": {
        "nodes": [
            {"id": "plate", "kind": "parameter", "attributes": {"thickness": 15}, "sources": [loc("D1")]},
            {"id": "hole-1", "kind": "feature", "feature_type": "hole", "sources": [loc("C1"), loc("D2")]},
            {"id": "orphan", "kind": "datum", "sources": []},
        ],
        "edges": [{"source": "hole-1", "target": "plate", "relation": "on"}],
    },
    "mem://solver_runs.json": {
        "runs": [
            {
                "solver_run_id": "sr-1",
                "load_case_row": loc("LC1", "pack"),
                "material": {"row": loc("M1", "pack")},
                "max_von_mises_MPa": 986.0,
            },
        ]
    },
    "mem://margins.json": {
        "margins": [
            {
                "load_case_id": "LC1",
                "quantity": "stress",
                "allowable": 355,
                "computed": 986,
                "governing_location": loc("node-7", "step"),
                "load_case_row": loc("LC1", "pack"),
            },
        ]
    },
    "mem://envelope.json": {
        "envelopes": [
            {
                "load_case_id": "LC1",
                "load_case_row": loc("LC1", "pack"),
                "variables": [
                    {"name": "thickness", "low": 10, "high": 40, "nominal": 15, "source": loc("D1")}
                ],
                "points": [{"inputs": {"thickness": 12}, "outputs": {}, "solver_run_id": "doe-1"}],
                "curve": [{"inputs": {"thickness": t}, "predicted_margin": 1.0} for t in (10, 20, 30)],
                "boundaries": [{"variable": "thickness", "threshold": 1.0, "value": 24.0}],
            }
        ]
    },
    "mem://report.json": {
        "run_id": "r1",
        "format": "docx",
        "claims": [
            {"id": "m1", "value": 0.36, "run_store_ref": "margins:/margins/0/allowable"},
            {"id": "s1", "value": 986.0, "run_store_ref": "solver_runs:/runs/0/max_von_mises_MPa"},
            {"id": "mat", "value": 0, "run_store_ref": "title_block:/material/value"},
            {"id": "t", "value": 30, "run_store_ref": "run_params:/overrides/thickness"},
        ],
        "sections": [{"key": "margins", "claim_ids": ["m1", "s1"]}, {"key": "inputs", "claim_ids": ["t"]}],
    },
    "mem://similar.json": {"similar": [{"part": "P-1", "score": 0.9}]},
}

BLOCKS = [
    ("b1_parser", "geometry", "mem://geometry.json"),
    ("b2_interpretation", "design_graph", "mem://design_graph.json"),
    ("b3_knowledge_graph", "similar_parts", "mem://similar.json"),
    ("b6_solvers", "solver_runs", "mem://solver_runs.json"),
    ("b6_solvers", "margins", "mem://margins.json"),
    ("b7_surrogate", "envelope", "mem://envelope.json"),
    ("b8_report", "report", "mem://report.json"),
    ("b8_report", "docx", "fabric://cleaned/r1/b8_report/report.docx"),
]


def read(uri: str) -> bytes | None:
    return json.dumps(DOCS[uri]).encode() if uri in DOCS else None


def setup(tmp_path) -> tuple[Catalogue, RunLineage]:
    cat = Catalogue(tmp_path / "cat.sqlite")
    for block, kind, uri in BLOCKS:
        version = "file" if kind == "docx" else "0.1.0"
        cat.register(
            "r1", block, "1.2.3", Artifact(kind=kind, uri=uri, schema_version=version, sources=[DRAWING])
        )
    narrative = {"purpose": "narrative", "model": "m-1", "prompt_version": "p-7", "data_class": "synthetic"}
    blocks = [
        BlockRun(
            block="b1_parser",
            version="1.2.3",
            status="ok",
            started="2026-11-26T10:00:00+00:00",
            completed="2026-11-26T10:00:01+00:00",
            inputs=["fabric://raw/drw/c1/plate.dxf"],
        ),
        BlockRun(
            block="b6_solvers",
            version="1.2.3",
            status="needs_review",
            inputs=["mem://step"],
            review=Review(decision="approve", reviewer="design-lead", at="2026-11-26T10:05:00+00:00"),
        ),
        BlockRun(
            block="b8_report",
            version="1.2.3",
            status="needs_review",
            model_calls=BlockRun.model_calls_of({"model_calls": [narrative], "claims": 4}),
            review=Review(decision="pending"),
        ),
    ]
    upload = Artifact(
        kind="dxf", uri="fabric://raw/drw/c1/plate.dxf", schema_version="file", sources=[DRAWING]
    )
    return cat, RunLineage(run_id="r1", state="awaiting_review", inputs=[upload], blocks=blocks)


def by_kind(records: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in records:
        out.setdefault(r["item_kind"], []).append(r)
    return out


def test_every_record_carries_the_fields_of_ac_p6_05(tmp_path):
    cat, run = setup(tmp_path)
    records = lineage_records(cat, run, read)
    for r in records:
        for key in (
            "run_id",
            "item_id",
            "artifact_kind",
            "artifact_uri",
            "block",
            "block_version",
            "sources",
            "model_calls",
            "review",
        ):
            assert key in r, key
        assert r["sources"], r["item_id"]  # principle 1: every output item keeps a locator
    k = by_kind(records)
    assert len(k["artifact"]) == len(BLOCKS)
    report = [r for r in records if r["block"] == "b8_report"]
    assert all(r["model_calls"] == [run.blocks[2].model_calls[0].model_dump()] for r in report)
    assert (
        report[0]["model_calls"][0]["prompt_version"] == "p-7"
        and report[0]["review"]["decision"] == "pending"
    )
    margins = k["margins.margin"][0]
    assert margins["review"] == {
        "decision": "approve",
        "reviewer": "design-lead",
        "at": "2026-11-26T10:05:00+00:00",
    }
    assert k["artifact"][0]["block"] == "b1_parser" and k["artifact"][0]["model_calls"] == []
    assert len(to_jsonl(records).splitlines()) == len(records)


def test_elements_take_their_own_locators(tmp_path):
    cat, run = setup(tmp_path)
    k = by_kind(lineage_records(cat, run, read))
    nodes = {r["label"]: r for r in k["design_graph.node"]}
    assert (
        nodes["hole-1"]["sources"] == [loc("C1"), loc("D2")] and nodes["hole-1"]["source_level"] == "element"
    )
    assert nodes["hole-1"]["item_id"].endswith("#/nodes/1") and nodes["hole-1"]["pointer"] == "/nodes/1"
    # A node without locators falls back to the artifact's, and says so.
    assert nodes["orphan"]["source_level"] == "artifact" and nodes["orphan"]["sources"][0]["file_id"] == "drw"
    margin = k["margins.margin"][0]
    assert margin["label"] == "LC1:stress" and margin["sources"] == [
        loc("node-7", "step"),
        loc("LC1", "pack"),
    ]
    run_row = k["solver_runs.solver_run"][0]
    assert run_row["sources"] == [loc("LC1", "pack"), loc("M1", "pack")]
    assert k["geometry.title_block_field"][0]["label"] == "material"
    assert k["similar_parts.similar"][0]["source_level"] == "artifact"  # unknown kind: top-level lists


def test_geometry_entities_are_counted_unless_asked_for(tmp_path):
    cat, run = setup(tmp_path)
    summary = next(r for r in lineage_records(cat, run, read) if r["artifact_kind"] == "geometry")
    assert summary["elements_not_listed"] == {"entities": 2} and summary["payload_read"]
    k = by_kind(lineage_records(cat, run, read, entities=True))
    assert [r["sources"] for r in k["geometry.entity"]] == [[loc("1A")], [loc("1B")]]


def test_envelope_elements(tmp_path):
    cat, run = setup(tmp_path)
    records = lineage_records(cat, run, read)
    k = by_kind(records)
    env = k["envelope.envelope"][0]
    assert env["sources"] == [loc("LC1", "pack"), loc("D1")]
    assert k["envelope.variable"][0]["sources"] == [loc("D1")]
    point = k["envelope.doe_point"][0]
    assert point["label"] == "doe-1" and point["source_level"] == "inherited"
    bound = k["envelope.boundary"][0]
    assert bound["sources"] == [loc("LC1", "pack"), loc("D1")]
    summary = next(r for r in records if r["item_kind"] == "artifact" and r["artifact_kind"] == "envelope")
    assert summary["elements_not_listed"] == {"/envelopes/0/curve": 3}


def test_report_claims_trace_through_the_run_store(tmp_path):
    cat, run = setup(tmp_path)
    k = by_kind(lineage_records(cat, run, read))
    claims = {r["label"]: r for r in k["report.claim"]}
    assert claims["m1"]["sources"] == [loc("node-7", "step"), loc("LC1", "pack")]
    assert claims["m1"]["run_store_ref"] == "margins:/margins/0/allowable"
    assert claims["s1"]["sources"] == [loc("LC1", "pack"), loc("M1", "pack")]
    assert claims["mat"]["sources"] == [loc("TB1")] and claims["mat"]["source_level"] == "inherited"
    # A run parameter is not a run artifact: the claim keeps the report's own locators.
    assert claims["t"]["source_level"] == "artifact" and claims["t"]["sources"][0]["file_id"] == "drw"
    sections = {r["label"]: r for r in k["report.section"]}
    assert sections["margins"]["sources"] == [loc("node-7", "step"), loc("LC1", "pack"), loc("M1", "pack")]
    assert sections["inputs"]["source_level"] == "artifact"


def test_binary_and_unreadable_artifacts_stay_artifact_level(tmp_path):
    cat, run = setup(tmp_path)
    docx = next(r for r in lineage_records(cat, run, read) if r["artifact_kind"] == "docx")
    assert docx["elements"] == 0 and not docx["payload_read"] and docx["sources"][0]["file_id"] == "drw"
    assert all(r["item_kind"] == "artifact" for r in lineage_records(cat, run, read=None))


def test_openlineage_events_follow_the_spec_shape(tmp_path):
    cat, run = setup(tmp_path)
    events = openlineage_events(cat, run)
    # Pipeline START, START and COMPLETE per block run; no pipeline end while a review is pending.
    assert [e["eventType"] for e in events] == ["START"] + ["START", "COMPLETE"] * 3
    for e in events:
        assert set(e) == {
            "eventType",
            "eventTime",
            "run",
            "job",
            "inputs",
            "outputs",
            "producer",
            "schemaURL",
        }
        assert e["schemaURL"] == OPENLINEAGE_SCHEMA and e["job"]["namespace"] == NAMESPACE
        uuid.UUID(e["run"]["runId"])
        assert datetime.fromisoformat(e["eventTime"]).tzinfo is not None
        for d in e["inputs"] + e["outputs"]:
            assert set(d) == {"namespace", "name", "facets"}
    b6_done = events[4]
    assert b6_done["job"]["name"] == "b6_solvers" and b6_done["run"]["runId"] == run_uuid("r1", "b6_solvers")
    assert [d["name"] for d in b6_done["outputs"]] == ["solver_runs.json", "margins.json"]
    facets = b6_done["run"]["facets"]
    assert (
        facets["parent"]["run"]["runId"] == run_uuid("r1") and facets["parent"]["job"]["name"] == "pipeline"
    )
    assert facets["edp_block"]["review"]["reviewer"] == "design-lead"
    assert facets["edp_block"]["version"] == "1.2.3"
    assert events[0]["inputs"] == [dataset("fabric://raw/drw/c1/plate.dxf")]
    assert dataset("fabric://raw/drw/c1/plate.dxf") == {
        "namespace": "fabric://raw",
        "name": "drw/c1/plate.dxf",
        "facets": {},
    }


def test_finished_runs_close_the_pipeline_run(tmp_path):
    cat, run = setup(tmp_path)
    done = openlineage_events(cat, run.model_copy(update={"state": "completed"}))
    assert done[-1]["eventType"] == "COMPLETE" and done[-1]["job"]["name"] == "pipeline"
    # Outputs of the block runs the run recorded (b1, b6, b8): 1 + 2 + 2 artifacts.
    assert len(done[-1]["outputs"]) == 5
    rejected = openlineage_events(cat, run.model_copy(update={"state": "rejected"}))
    assert rejected[-1]["eventType"] == "ABORT"
