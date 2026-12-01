"""MCP block tools over the SDK's in-process client, and the stdio entry point (ADR-0012)."""

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp_types import INVALID_PARAMS

from edp_contracts import Artifact, BlockContract, BlockRequest, BlockResult, SourceLocator
from edp_contracts.registry import discover_blocks
from edp_kit.events import InMemoryEventBus
from edp_mcp import LIST_BLOCKS, build_server
from edp_mcp.__main__ import main
from mcp import Client, MCPError, StdioServerParameters

REPO = Path(__file__).resolve().parents[2]
DXF = REPO / "eval" / "golden" / "data" / "synthetic" / "syn-iso-plate-000.dxf"


@dataclass
class FakeBlock:
    """Copies its inputs' source locators onto one output per produced kind (plan principle 1)."""

    name: str = "b9_fake"
    version: str = "1.2.3"
    accepts: set[str] = field(default_factory=lambda: {"geometry"})
    produces: set[str] = field(default_factory=lambda: {"design_graph"})
    fail: bool = False

    def run(self, req: BlockRequest) -> BlockResult:
        if self.fail:
            raise RuntimeError("solver crashed")
        sources = [s for a in req.inputs for s in a.sources]
        outputs = [
            Artifact(kind=k, uri=f"fake://{req.run_id}/{k}", schema_version="0.1", sources=sources)
            for k in sorted(self.produces)
        ]
        return BlockResult(run_id=req.run_id, status="ok", outputs=outputs, metrics={"seen": len(req.inputs)})


def _request(kind: str = "geometry") -> dict[str, Any]:
    loc = SourceLocator(file_id="sha256:abc", version="c1", handle="1F", confidence=1.0)
    art = Artifact(kind=kind, uri="s3://edp-fabric/x/geometry.json", schema_version="0.1", sources=[loc])
    return BlockRequest(run_id="run-mcp-1", inputs=[art], params={"domain_pack": "construction"}).model_dump(
        mode="json"
    )


def _with_client(server: Any, fn: Any) -> Any:
    async def go() -> Any:
        async with Client(server) as client:
            return await fn(client)

    return anyio.run(go)


def test_lists_one_tool_per_block_plus_list_blocks() -> None:
    server = build_server({"b9_fake": FakeBlock()})
    tools = _with_client(server, lambda c: c.list_tools()).tools
    assert [t.name for t in tools] == [LIST_BLOCKS, "b9_fake"]
    fake = tools[1]
    assert "1.2.3" in (fake.description or "")
    assert "Accepts artifact kinds: geometry" in (fake.description or "")
    assert "Produces: design_graph" in (fake.description or "")
    assert set(fake.input_schema["properties"]) == {"run_id", "inputs", "params"}
    assert set(fake.input_schema["required"]) == {"run_id", "inputs"}
    assert fake.output_schema is not None and "status" in fake.output_schema["properties"]


def test_call_block_returns_block_result_with_source_locators() -> None:
    bus = InMemoryEventBus()
    server = build_server({"b9_fake": FakeBlock()}, bus=bus)
    res = _with_client(server, lambda c: c.call_tool("b9_fake", _request()))
    assert not res.is_error
    result = BlockResult.model_validate(res.structured_content)
    assert result.run_id == "run-mcp-1" and result.status == "ok"
    assert result.outputs[0].kind == "design_graph"
    assert result.outputs[0].sources[0].handle == "1F"  # locator carried through (principle 1)
    assert BlockResult.model_validate_json(res.content[0].text) == result
    assert [e.subject for e in bus.history] == ["run.block.started", "run.block.completed"]


def test_list_blocks_tool_returns_contracts() -> None:
    server = build_server({"b9_fake": FakeBlock()})
    res = _with_client(server, lambda c: c.call_tool(LIST_BLOCKS, {}))
    contracts = [BlockContract.model_validate(b) for b in res.structured_content["blocks"]]
    assert contracts == [BlockContract.of(FakeBlock())]


def test_bad_request_is_a_tool_error() -> None:
    server = build_server({"b9_fake": FakeBlock()})
    res = _with_client(server, lambda c: c.call_tool("b9_fake", {"inputs": "not a list"}))
    assert res.is_error
    assert "invalid BlockRequest" in res.content[0].text
    assert "run_id" in res.content[0].text


def test_wrong_artifact_kind_is_a_tool_error() -> None:
    server = build_server({"b9_fake": FakeBlock()})
    res = _with_client(server, lambda c: c.call_tool("b9_fake", _request(kind="step")))
    assert res.is_error
    assert "does not accept artifact kinds ['step']" in res.content[0].text


def test_block_exception_is_a_tool_error_and_failed_event() -> None:
    bus = InMemoryEventBus()
    server = build_server({"b9_fake": FakeBlock(fail=True)}, bus=bus)
    res = _with_client(server, lambda c: c.call_tool("b9_fake", _request()))
    assert res.is_error and res.content[0].text == "RuntimeError: solver crashed"
    assert bus.history[-1].subject == "run.block.failed"


def test_unknown_tool_is_a_protocol_error() -> None:
    server = build_server({"b9_fake": FakeBlock()})

    async def go(c: Client) -> MCPError | None:
        try:
            await c.call_tool("b0_missing", _request())
        except MCPError as exc:
            return exc
        return None

    err = _with_client(server, go)
    assert err is not None and err.code == INVALID_PARAMS and "Unknown tool: b0_missing" in err.message


def test_reserved_and_mismatched_names_are_refused() -> None:
    with pytest.raises(ValueError, match="reserved"):
        build_server({LIST_BLOCKS: FakeBlock(name=LIST_BLOCKS)})
    with pytest.raises(ValueError, match="is named"):
        build_server({"b1_parser": FakeBlock()})


def test_default_server_exposes_every_registered_block() -> None:
    registered = discover_blocks()
    tools = _with_client(build_server(), lambda c: c.list_tools()).tools
    assert [t.name for t in tools] == [LIST_BLOCKS, *sorted(registered)]


def test_entry_needs_a_data_dir(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("EDP_DATA_DIR", raising=False)
    assert main([]) == 2
    assert "EDP_DATA_DIR" in capsys.readouterr().err


def test_stdio_entry_runs_the_real_parser(tmp_path: Path) -> None:
    """``python -m edp_mcp`` over stdio: block 1 parses a drawing ingested into the same Fabric."""
    from edp_fabric import FabricStore

    upload = FabricStore(tmp_path / "fabric").ingest(DXF.name, DXF.read_bytes(), uploader="test")
    req = BlockRequest(run_id="run-mcp-stdio", inputs=[upload.as_artifact()]).model_dump(mode="json")
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "edp_mcp", "--data-dir", str(tmp_path)], cwd=str(REPO)
    )

    async def go(c: Client) -> Any:
        names = [t.name for t in (await c.list_tools()).tools]
        return names, await c.call_tool("b1_parser", req)

    names, res = _with_client(params, go)
    assert "b1_parser" in names
    assert not res.is_error, res.content
    result = BlockResult.model_validate(res.structured_content)
    assert result.status in {"ok", "needs_review"}
    geometry = [o for o in result.outputs if o.kind == "geometry"]
    assert geometry and geometry[0].sources
    assert geometry[0].sources[0].file_id == upload.as_artifact().sources[0].file_id
