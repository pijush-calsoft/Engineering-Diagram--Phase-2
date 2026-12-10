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


def _feature_graph():
    from edp_contracts.artifacts.design_graph import DesignEdge, DesignGraph, DesignNode
    from edp_contracts.block import SourceLocator

    def loc(h):
        return SourceLocator(file_id="f", version="v", handle=h, confidence=0.7)

    nodes, edges = [], []
    for fid, handle in (("hole1", "C1"), ("hole2", "C2")):
        nodes.append(DesignNode(id=fid, kind="feature", feature_type="hole", sources=[loc(handle)]))
        for name, value in (("diameter", 1.0), ("x", 2.0), ("y", 3.0)):
            nodes.append(
                DesignNode(
                    id=f"{fid}.{name}",
                    kind="parameter",
                    attributes={"name": name, "value": value, "unit": "in", "value_mm": value * 25.4},
                    sources=[loc(handle)],
                )
            )
            edges.append(DesignEdge(source=fid, target=f"{fid}.{name}", relation="has_parameter"))
    return DesignGraph(nodes=nodes, edges=edges), {h: loc(h) for h in ("C1", "C2", "A9", "A10")}


def test_feature_edits_add_remove_and_change_type_and_keep_the_record():
    import pytest as _pt

    from edp_kit import (
        CorrectionError,
        apply_feature_edits,
        check_corrections_kept,
        feature_changes,
        live_features,
        parse_feature_edits,
    )

    g, locators = _feature_graph()
    handles = set(locators)
    hole = {"diameter": 0.5, "x": 4.0, "y": 0.0}
    for bad in (
        "x",
        [{"action": "move", "id": "hole1"}],
        [{"action": "remove", "id": "hole9"}],
        [{"action": "remove", "id": "hole1"}, {"action": "remove", "id": "hole1"}],
        [{"action": "retype", "id": "hole1", "type": "hole", "values": hole}],  # already a hole
        [{"action": "retype", "id": "hole1", "type": "pocket", "values": {}}],
        [{"action": "retype", "id": "hole1", "type": "slot", "values": {"length": 1.0, "width": 2.0}}],
        [{"action": "add", "type": "hole", "values": hole, "handles": []}],  # must be picked
        [{"action": "add", "type": "hole", "values": hole, "handles": ["ZZ"]}],  # not on the drawing
        [{"action": "add", "type": "hole", "values": hole, "handles": ["C1"]}],  # already hole1
        [{"action": "add", "type": "hole", "values": {"diameter": 0.0, "x": 1, "y": 1}, "handles": ["A9"]}],
        [{"action": "add", "type": "hole", "values": {"diameter": 1.0}, "handles": ["A9"]}],
    ):
        with _pt.raises(CorrectionError):
            parse_feature_edits(g, bad, handles)
    assert parse_feature_edits(g, None) == []
    edits = parse_feature_edits(
        g,
        [
            {"action": "remove", "id": "hole1"},
            {"action": "retype", "id": "hole2", "type": "slot", "values": {"length": 2.0, "width": 0.5}},
            {"action": "add", "type": "hole", "values": hole, "handles": ["A9", "A9"]},
            {"action": "add", "type": "hole", "values": hole, "handles": ["C1"]},  # hole1 goes: allowed
        ],
        handles,
    )
    with _pt.raises(CorrectionError):
        check_corrections_kept(g, {"hole1.diameter": 2.0}, edits)  # hole1 is removed in this review
    out = apply_feature_edits(g, edits, "design lead", "t0", locators)
    nodes = {n.id: n for n in out.nodes}
    assert [f.id for f in live_features(out)] == ["slot1", "hole3", "hole4"]
    assert (
        nodes["hole1"].attributes["removed"]
        and nodes["hole1"].attributes["removed_values"]["diameter"] == 1.0
    )
    assert "hole1.diameter" not in nodes and not any(e.source == "hole1" for e in out.edges)
    assert nodes["hole2"].attributes["retyped_to"] == "slot1" and nodes["slot1"].sources[0].handle == "C2"
    a = nodes["hole3.diameter"].attributes
    assert (a["value"], a["unit"], a["value_mm"]) == (0.5, "in", _pt.approx(12.7))  # drawing units kept
    assert a["association"] == "reviewed" and nodes["hole3"].sources[0].handle == "A9"
    assert [s.handle for s in nodes["hole3"].sources] == ["A9"]  # picked twice, kept once
    assert [(c["change"], c["id"]) for c in feature_changes(out)] == [
        ("removed", "hole1"),
        ("retyped", "slot1"),
        ("added", "hole3"),
        ("added", "hole4"),
    ]
    assert [f.id for f in live_features(g)] == ["hole1", "hole2"]  # the graph as read is unchanged
