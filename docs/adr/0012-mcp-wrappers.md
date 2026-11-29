# ADR-0012: MCP wrappers for the blocks

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-27 |
| Phase | Phase 1 (platform services; "MCP wrappers" in the Phase 1 log, [phase-1.md](../progress/phase-1.md) §6 item 3) |

## Context

The plan's plug-in contract gives every block `POST /run`, `GET /health` and `GET /contract`, "plus an MCP tool with the same signature" (plan §3, as recorded in [plan-vs-deck.md](../reference/plan-vs-deck.md) I1). Plan §2.2 and Appendix A name the MCP wrappers and an `mcp/` folder. The deck describes the plug-in endpoints differently (manifest, `/status`, `/result`, permissions, lifecycle; deck slide 38) and does not name MCP for the blocks; the repository follows the plan (plan-vs-deck I1).

The HTTP side exists: `edp_kit.service.create_block_app` wraps any `Block` in a FastAPI app around `run_block`, which checks the accepted artifact kinds and publishes `run.block.*` events (Appendix B). Every block from `b1_parser` to `b8_report` is registered under the `edp.blocks` entry point.

The POC runs on one machine with no containers (OD-21) and on local adapters (ADR-0008). Neither the plan nor the deck says which transport the MCP tools use, who may call them, or how calls are authenticated.

## Options considered

| Option | Source | Notes |
|---|---|---|
| A. One MCP server process exposing one tool per registered block plus `list_blocks`, stdio transport only | plan §3 ("an MCP tool with the same signature"), §2.2 | No network listener; the MCP host starts the process. Same contract as `POST /run`, through the same `run_block` |
| B. One MCP server per block (one process each, as each block "ships as its own container", plan §3) | plan §3 | Matches the per-block container model, but on a no-container POC it means eight processes to configure, each with its own data folder |
| C. Streamable HTTP transport (the SDK's networked transport) | MCP SDK | Needs a port, transport security and authentication, none of which the POC has (OD-21, OD-69) |
| D. Expose the orchestrator's stub blocks for blocks that are not real yet | Phase 1 skeleton (`edp_orchestrator.stubs`) | Every block is registered now; would add a dependency on `edp-orchestrator` (LangGraph) for no tool |

## Decision

Proposed: **Option A**, real blocks only.

- Package `edp-mcp` (`mcp/`), MCP Python SDK 2.3.0 (MIT), low-level `mcp.server.Server`.
- `edp_mcp.build_server(blocks=None, bus=None)` builds one tool per block from `edp_contracts.registry.discover_blocks()`. Tool name = block name. Input schema = `BlockRequest` (`run_id`, `inputs`, `params`); output schema = `BlockResult`. The description gives the block's version, contract version and accepted and produced kinds.
- A call validates the arguments as a `BlockRequest` and runs `edp_kit.service.run_block` in a worker thread (blocks are synchronous; solver runs take minutes). The `BlockResult` comes back as structured content and as the same JSON in one text block. Errors map as `POST /run` maps them: a bad request, a wrong artifact kind or a block exception is a tool result with `isError: true` and the message; an unknown tool name is a JSON-RPC invalid-params error. A `failed` or `needs_review` result is a normal result.
- `list_blocks` returns each block's `GET /contract` body (`BlockContract`).
- Entry point `python -m edp_mcp --data-dir <folder>` serves over **stdio only**: no port is opened. `--data-dir` sets `EDP_DATA_DIR`, which entry-point blocks use to find the local Data Fabric, as the orchestrator CLI and the console do. Without it the variable must be set; otherwise the process exits with code 2.
- Source locators pass through unchanged (plan principle 1): the wrapper does not touch `sources`.

## Consequences

- An MCP host (an IDE or a desktop assistant) can list the blocks and run any of them on Fabric artifacts with the same request and result as `POST /run`. The tests use the SDK's in-process client and also start `python -m edp_mcp` over stdio and run the real block 1 on a synthetic DXF.
- The stdio entry passes no event bus, so blocks run through MCP do not appear in the console's run view or in the Data Catalogue's run records; the orchestrator's review stops (HITL) do not apply to them. A caller can run block 6 or block 8 directly, outside the orchestrator's graph.
- **Security (POC).** The tools run blocks with whatever inputs and params the caller sends. There is no authentication, no authorisation and no per-call identity: whoever can start the process (that is, the local user) can call every block. Blocks read and write the Data Fabric under `EDP_DATA_DIR` with that user's file permissions. Block 1 may send a scanned drawing to the model API (OD-39). This is acceptable only because the server is reachable through stdio alone (OD-69).
- The MCP SDK pulls in `pywin32` on Windows; its licence entry in `scripts/ci/license_policy.toml` is pending sign-off (OD-64). The licence gate passes (plan §9).
- Option B remains possible later: `build_server({name: block})` already builds a one-block server.

## Open items

- OD-69: stdio only; which blocks are exposed; no authentication in the POC; who may call the tools.
- Publishing `run.block.*` events and catalogue run records for MCP calls (pass a bus that reaches the console, or record runs in the catalogue): not built.
- Whether direct block calls through MCP must respect the review stops the orchestrator enforces (for example block 8 after block 6 asks for review): not specified in plan or deck.
- Tool authentication and per-call identity when blocks run as separate services (plan §4.1 names step-ca mTLS for services; nothing for MCP): not specified.

## Sources

- Plan §2.2, §3, Appendix A, principle 1, §9; plan-vs-deck I1.
- Deck slide 38 (plug-in endpoints, deck position).
- [open-decisions.md](../open-decisions.md): OD-21, OD-39, OD-64, OD-69.
- ADR-0008 (local-first adapters), ADR-0010 (domain packs, `params["domain_pack"]`).
