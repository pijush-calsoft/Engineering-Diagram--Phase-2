# MCP server wrappers (`edp-mcp`)

**Status: built 2026-11-27 (local POC).** One MCP tool per block with the same signature as `POST /run` (plan §2.2, §3; [ADR-0012](../docs/adr/0012-mcp-wrappers.md), Proposed). Built on the MCP Python SDK 2.3.0 (MIT), low-level `mcp.server.Server`.

## What it exposes

| Tool | Input | Output |
|---|---|---|
| `<block name>` (for example `b1_parser`, `b6_solvers`) | A `BlockRequest`: `run_id`, `inputs` (list of `Artifact` with source locators), `params` | The `BlockResult` as JSON: in `structuredContent`, and the same JSON as one text block |
| `list_blocks` | none | `{"blocks": [...]}`: the `GET /contract` body of each block (name, version, contract version, accepts, produces) |

- Tools are the blocks registered under the `edp.blocks` entry point (`edp_contracts.registry.discover_blocks()`), at present `b1_parser` to `b8_report`. The orchestrator's stub blocks are **not** exposed (OD-69): every block now has a registered implementation, and using the stubs would make this package depend on `edp-orchestrator`.
- Each tool's description gives the block's version and its accepted and produced artifact kinds. The tool's input schema is the JSON Schema of `BlockRequest` and its output schema that of `BlockResult` (as exported in `contracts/schemas/`).
- A call runs through `edp_kit.service.run_block`, the same function as `POST /run` (`create_block_app`), so the behaviour matches:

| `POST /run` | MCP tool |
|---|---|
| 200 with `BlockResult` | result with `structuredContent` = `BlockResult` |
| 422 (an input kind the block does not accept) | tool result with `isError: true` and the message |
| 422 from FastAPI (body is not a `BlockRequest`) | tool result with `isError: true`, `invalid BlockRequest: …` |
| 500 (block raised) | tool result with `isError: true` and `ExceptionType: message` |
| no such service | unknown tool name: JSON-RPC error `-32602` (`Unknown tool: …`) |

  A `BlockResult` with `status` `failed` or `needs_review` is a normal result, not a tool error, as with `POST /run`.
- Source locators pass through unchanged (plan principle 1): the tool returns the block's outputs with their `sources`.

## Run it

```bash
uv run python -m edp_mcp --data-dir var/mcp     # serve over stdio
```

- **stdio only.** The process opens no network port (local POC, OD-21, OD-69). An MCP client starts it as a subprocess and talks over its stdin and stdout; anything the blocks print goes to stderr.
- **Data folder.** Blocks built through the entry point find the local Data Fabric through `EDP_DATA_DIR`, as the orchestrator CLI (`--real-blocks`) and the console do (ADR-0008). `--data-dir` sets it; without the flag the variable must already be set, otherwise the server exits with code 2. Point it at the console's or CLI's folder (for example `--data-dir var/console`) to work on artifacts they ingested.
- Artifact URIs in a request are Fabric URIs (`s3://edp-fabric/…`) from an earlier ingest or block output. The server does not ingest files; upload through the console, or ingest with `edp_fabric.FabricStore`.
- Block 1 calls the Model Gateway for scanned drawings and reads the gateway settings from `.env` as usual (ADR-0009); no other block calls a model yet. Blocks 5 and 6 need CadQuery, Gmsh and CalculiX ([setup guide §3a](../docs/setup/local-environment.md)). Domain blocks 4 to 8 pass through unless `params` names a pack, for example `{"domain_pack": "construction"}` (ADR-0010).

Example client configuration (any MCP host that starts stdio servers), run from the repository root:

```json
{"command": "uv", "args": ["run", "--frozen", "python", "-m", "edp_mcp", "--data-dir", "var/mcp"]}
```

## In Python

```python
from mcp import Client
from edp_mcp import build_server

server = build_server()  # every registered block; or build_server({"b9_x": block}, bus=bus)
async with Client(server) as client:  # in-process, as the tests do
    result = await client.call_tool("b1_parser", request.model_dump(mode="json"))
```

`bus` (an `edp_kit.events.EventBus`) receives `run.block.started`, `run.block.completed` and `run.block.failed`, as with `create_block_app`. The stdio entry passes no bus, so blocks run through MCP do not reach the console's event stream or the Data Catalogue's run records (ADR-0012, open items).

## Security (POC)

Whoever can start the process can run any block with any inputs and params. There is no authentication or authorisation, and calls are not attributed to a person (OD-69). Blocks read and write the Data Fabric under `EDP_DATA_DIR` with the permissions of the user who started the process. Client data rules still apply (plan principle 7, OD-39): a scan sent to block 1 may go to the model API.

## Tests

```bash
uv run --frozen pytest mcp/tests     # 11 tests: in-process client with a fake block; stdio entry with the real block 1
```

## Files

| File | Purpose |
|---|---|
| `src/edp_mcp/server.py` | `build_server(blocks=None, bus=None)`: block tools, `list_blocks`, call handling |
| `src/edp_mcp/__main__.py` | stdio entry, `--data-dir` |
| `tests/test_edp_mcp.py` | Tests |

Sources: plan §2.2, §3, Appendix A; [plan-vs-deck.md](../docs/reference/plan-vs-deck.md) I1.
