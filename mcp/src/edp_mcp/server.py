"""MCP server: one tool per block with the same signature as ``POST /run`` (plan §2.2, §3; ADR-0012).

Tool name = block name. Tool input = the ``BlockRequest`` fields (``run_id``, ``inputs``, ``params``).
Tool output = the ``BlockResult`` as JSON, both as structured content and as one text block. The
block runs through ``edp_kit.service.run_block``, the same function behind ``POST /run``, so the
accepted-kinds check and the run events are the same. A ``list_blocks`` tool returns each block's
``GET /contract`` body (name, version, accepts, produces).

Blocks come from ``edp_contracts.registry.discover_blocks()`` (the ``edp.blocks`` entry point).
Only registered blocks are exposed; the orchestrator's stub blocks are not (OD-69).
"""

import json
from collections.abc import Mapping
from typing import Any

import anyio.to_thread
import mcp_types as types
from mcp.server import Server
from mcp.server.context import ServerRequestContext
from mcp.shared.exceptions import MCPError
from pydantic import ValidationError

from edp_contracts import Block, BlockContract, BlockRequest, BlockResult
from edp_contracts.block import CONTRACT_VERSION
from edp_contracts.registry import discover_blocks
from edp_kit.events import EventBus
from edp_kit.service import run_block

SERVER_NAME = "edp-blocks"
LIST_BLOCKS = "list_blocks"


def _description(block: Block) -> str:
    return (
        f"Run EDP block {block.name} version {block.version} (plug-in contract {CONTRACT_VERSION}, plan §3). "
        f"Accepts artifact kinds: {', '.join(sorted(block.accepts)) or 'none'}. "
        f"Produces: {', '.join(sorted(block.produces)) or 'none'}. "
        "Input is a BlockRequest (run_id, inputs, params); output is the BlockResult as JSON, "
        "the same body as the block's POST /run."
    )


def block_tool(block: Block) -> types.Tool:
    return types.Tool(
        name=block.name,
        title=f"{block.name} {block.version}",
        description=_description(block),
        input_schema=BlockRequest.model_json_schema(),
        output_schema=BlockResult.model_json_schema(),
        # Blocks write artifacts to the Data Fabric and may call the Model Gateway.
        annotations=types.ToolAnnotations(read_only_hint=False, open_world_hint=False),
    )


LIST_BLOCKS_TOOL = types.Tool(
    name=LIST_BLOCKS,
    title="List blocks",
    description=(
        "List the EDP blocks this server exposes as tools: name, version, contract version, "
        "accepted and produced artifact kinds (the GET /contract body of each block, plan §3)."
    ),
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    output_schema={
        "type": "object",
        "properties": {"blocks": {"type": "array", "items": BlockContract.model_json_schema()}},
        "required": ["blocks"],
    },
    annotations=types.ToolAnnotations(read_only_hint=True, open_world_hint=False),
)


def _error(message: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=message)], is_error=True)


def _ok(payload: dict[str, Any]) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(text=json.dumps(payload, ensure_ascii=False))], structured_content=payload
    )


def build_server(blocks: Mapping[str, Block] | None = None, bus: EventBus | None = None) -> Server[Any]:
    """Build the MCP server. ``blocks`` defaults to every block registered under ``edp.blocks``.

    ``bus`` receives the ``run.block.*`` events, as with ``create_block_app``.
    """
    registry: dict[str, Block] = dict(discover_blocks() if blocks is None else blocks)
    for name, block in registry.items():
        if name != block.name:
            raise ValueError(f"block registered as {name!r} is named {block.name!r}")
    if LIST_BLOCKS in registry:
        raise ValueError(f"a block may not be named {LIST_BLOCKS!r}: that tool name is reserved")
    tools = [LIST_BLOCKS_TOOL] + [block_tool(registry[n]) for n in sorted(registry)]

    async def on_list_tools(
        ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def on_call_tool(
        ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        if params.name == LIST_BLOCKS:
            contracts = [BlockContract.of(registry[n]).model_dump(mode="json") for n in sorted(registry)]
            return _ok({"blocks": contracts})
        block = registry.get(params.name)
        if block is None:
            raise MCPError(code=types.INVALID_PARAMS, message=f"Unknown tool: {params.name}")
        try:
            req = BlockRequest.model_validate(params.arguments or {})
        except ValidationError as exc:
            return _error(f"invalid BlockRequest: {exc}")
        try:
            # Blocks are synchronous and may run for minutes (solvers): keep the event loop free.
            result = await anyio.to_thread.run_sync(run_block, block, req, bus)
        except ValueError as exc:  # POST /run answers 422 here
            return _error(str(exc))
        except Exception as exc:  # noqa: BLE001 - POST /run answers 500 with the same detail
            return _error(f"{type(exc).__name__}: {exc}")
        return _ok(result.model_dump(mode="json"))

    return Server(
        SERVER_NAME,
        version=_package_version(),
        instructions=(
            "Each tool runs one EDP block with the plug-in contract of plan §3: send a BlockRequest, "
            "get a BlockResult. Artifact URIs refer to the local Data Fabric (EDP_DATA_DIR)."
        ),
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


def _package_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("edp-mcp")
    except PackageNotFoundError:
        return "0.0.0"
