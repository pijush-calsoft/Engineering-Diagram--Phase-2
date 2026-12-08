import pytest
from fastapi.testclient import TestClient

from edp_contracts import Artifact, BlockRequest, BlockResult, SourceLocator
from edp_contracts.events import RUN_BLOCK_COMPLETED, RUN_BLOCK_FAILED, RUN_BLOCK_STARTED
from edp_kit import InMemoryEventBus, UnknownSubjectError, create_block_app, run_block


class Echo:
    name = "echo"
    version = "1.0"
    accepts = {"geometry"}
    produces = {"geometry"}

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def run(self, req: BlockRequest) -> BlockResult:
        if self.fail:
            raise RuntimeError("boom")
        return BlockResult(run_id=req.run_id, status="ok", outputs=req.inputs, metrics={"n": len(req.inputs)})


def request(kind: str = "geometry") -> BlockRequest:
    loc = SourceLocator(file_id="f", version="c", confidence=1)
    return BlockRequest(
        run_id="r1", inputs=[Artifact(kind=kind, uri="fabric://x", schema_version="0.1.0", sources=[loc])]
    )


def test_bus_rejects_unknown_subjects_and_filters_by_prefix():
    bus = InMemoryEventBus()
    seen = []
    bus.subscribe("run.", seen.append)
    with pytest.raises(UnknownSubjectError):
        bus.publish("run.whatever", {})
    bus.publish("fabric.file.ingested", {})
    bus.publish(RUN_BLOCK_STARTED, {"run_id": "r"})
    assert [e.subject for e in seen] == [RUN_BLOCK_STARTED]
    assert [e.seq for e in bus.history] == [1, 2]


def test_run_block_publishes_started_and_completed_with_appendix_b_fields():
    bus = InMemoryEventBus()
    run_block(Echo(), request(), bus)
    assert bus.subjects() == [RUN_BLOCK_STARTED, RUN_BLOCK_COMPLETED]
    done = bus.history[-1].payload
    assert {"run_id", "block", "version", "metrics", "flags"} <= done.keys()


def test_run_block_publishes_failed_and_reraises():
    bus = InMemoryEventBus()
    with pytest.raises(RuntimeError):
        run_block(Echo(fail=True), request(), bus)
    assert bus.subjects() == [RUN_BLOCK_STARTED, RUN_BLOCK_FAILED]


def test_run_block_rejects_kinds_the_block_does_not_accept():
    with pytest.raises(ValueError):
        run_block(Echo(), request("margins"))


def test_http_endpoints():
    client = TestClient(create_block_app(Echo(), schema_versions={"geometry": "0.1.0"}))
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/contract").json()["accepts"] == ["geometry"]
    r = client.post("/run", json=request().model_dump(mode="json"))
    assert r.status_code == 200 and BlockResult.model_validate(r.json()).status == "ok"
    assert client.post("/run", json=request("margins").model_dump(mode="json")).status_code == 422
    failing = TestClient(create_block_app(Echo(fail=True)))
    assert failing.post("/run", json=request().model_dump(mode="json")).status_code == 500


def test_overrides_accept_only_known_positive_sizes():
    from edp_kit import OverrideError, overrides, parse_overrides

    assert parse_overrides(None) == {} and parse_overrides({"thickness": 25}) == {"thickness": 25.0}
    req = BlockRequest(run_id="r", inputs=[], params={"overrides": {"thickness": 12.5}})
    assert overrides(req) == {"thickness": 12.5}
    for bad in ({"length": 300}, {"thickness": 0}, {"thickness": "25"}, {"thickness": True}, [25]):
        with pytest.raises(OverrideError):
            parse_overrides(bad)


def _graph():
    from edp_contracts import SourceLocator
    from edp_contracts.artifacts.design_graph import DesignEdge, DesignGraph, DesignNode

    loc = SourceLocator(file_id="f", version="v", handle="A1", confidence=0.7)
    return DesignGraph(
        nodes=[
            DesignNode(id="hole1", kind="feature", feature_type="hole"),
            DesignNode(
                id="hole1.diameter",
                kind="parameter",
                attributes={
                    "name": "diameter",
                    "value": 1.0,
                    "unit": "in",
                    "value_mm": 25.4,
                    "association": "geometry_only",
                    "confidence": 0.7,
                },
                sources=[loc],
            ),
            DesignNode(
                id="dim.9E", kind="parameter", attributes={"value": 15.0, "association": "part_level"}
            ),
        ],
        edges=[DesignEdge(source="hole1", target="hole1.diameter", relation="has_parameter")],
    )


def test_corrections_are_checked_and_keep_what_was_read():
    import pytest as _pt

    from edp_kit import (
        CorrectionError,
        apply_corrections,
        confidence_by_feature,
        corrected,
        parse_corrections,
    )

    g = _graph()
    assert parse_corrections(g, None) == {}
    assert parse_corrections(g, {"hole1.diameter": 1.0}) == {}  # unchanged: nothing to correct
    for bad in (
        {"hole1": 2.0},
        {"nope": 2.0},
        {"hole1.diameter": -1},
        {"hole1.diameter": True},
        {"hole1.diameter": float("nan")},
        ["x"],
    ):
        with _pt.raises(CorrectionError):
            parse_corrections(g, bad)
    out = apply_corrections(g, parse_corrections(g, {"hole1.diameter": 1.25}), "design lead", "t0")
    a = next(n for n in out.nodes if n.id == "hole1.diameter").attributes
    assert (a["value"], a["value_mm"]) == (1.25, pytest.approx(31.75))  # inches stay inches
    assert (a["corrected_from"], a["corrected_from_mm"], a["corrected_by"]) == (1.0, 25.4, "design lead")
    assert a["association"] == "reviewed" and a["confidence"] == 1.0
    assert next(n for n in g.nodes if n.id == "hole1.diameter").attributes["value"] == 1.0  # copy
    assert corrected(out) == ["hole1.diameter"] and corrected(g) == []
    assert confidence_by_feature(g) == {
        "hole1": {"readings": 1, "min": 0.7, "mean": 0.7},
        "part": {"readings": 1, "min": 1.0, "mean": 1.0},
    }
