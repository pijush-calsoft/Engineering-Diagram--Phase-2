# ADR-0014: Floor plans on their own pipeline, designed through chat

| | |
|---|---|
| Status | Proposed |
| Date | 2026-12-02 |
| Phase | Release 1 extension (owner direction 2026-12-02; OD-79) |

## Context

The owner asked on 2026-12-02 for the platform to create floor plans, not only base plates, and to design them through chat: create a plan from a description, and change it by asking. The owner chose both creating and reading floor plans, every kind of check (room and layout rules, structure, areas and quantities), and creating and editing by chat. This ADR covers the first phase: designing through chat, with the plan, its drawing and a 3D model. Reading floor-plan drawings and the checks come in later phases (OD-79).

Neither the plan nor the deck describes floor plans. The plan describes "a chat-driven orchestrator" (plan §1; ADR-0001) and routes every model call through the Model Gateway (ADR-0009). Blocks talk only through `edp_contracts` (plan §3), and every output item carries a source locator (plan principle 1).

## Options considered

| Option | Source | Notes |
|---|---|---|
| The model draws the plan (writes geometry or DXF directly) | None | Values could not be traced or checked; a model can produce overlapping or impossible geometry |
| The model writes a typed brief, and code lays it out | Plan principle 1, ADR-0009 | Every size traces to the brief or a pack setting; the layout refuses an impossible brief with reasons |
| Floor plans through blocks 1 to 8 | Plan §2.1 | Blocks 2 to 8 are built for machined parts and base plates; a floor plan would pass through them or stop on flags that do not apply |
| A separate floor-plan pipeline with its own blocks | ADR-0001 (LangGraph orchestrator), ADR-0010 (domain packs) | The same orchestrator, catalogue, fabric, review stops and audit trail; its own checkpoint database |

## Decision

Proposed:

- **The model writes a brief, never geometry.** The design chat (`edp_floorplan.chat`) asks the text model through the Model Gateway for a `PlanBrief`. It holds the footprint, the storeys and the rooms with target areas, optional fixed sizes and sides, and an `assumptions` list of everything the person did not say. The reply is validated against the schema. Editing passes the current brief as data and asks for the whole changed brief and a list of changes.
- **Code lays the brief out and checks it before any run.** `edp_floorplan.layout` is deterministic:
  - a rectangular footprint with outside walls;
  - one row of rooms, or two rows with a corridor;
  - every room has a door to the corridor;
  - an entrance;
  - windows sized from the pack's window-to-floor ratio;
  - the stair lined up on every storey.

  A brief it cannot lay out raises its reasons, which go back to the model once; if the layout still refuses, nothing runs and the person is told why.
- **Contract additions** (additive): artifact kinds `floor_plan_brief` and `floor_plan`, schema 0.1.0. A `floor_plan` has levels, wall centrelines, openings on walls, room polygons with net areas, and slabs, in millimetres. Every element has source locators: the brief row and the pack settings that sized it.
- **A floor-plan pipeline** with block `fp_design`, version 0.1.0. It takes a `floor_plan_brief` and produces the `floor_plan`, a dimensioned DXF (`dxf`) and a display mesh (`plan_model`). It runs on its own `Orchestrator` (checkpoints in `checkpoints_floorplan.sqlite`) and shares the catalogue, fabric, events, review stops and audit trail. The run stops for a person's review when the brief carries assumptions or the layout changed something.
- **Each change is a new run**, as a thickness change is (OD-63). The earlier plan stays as it was, and the chat turn is recorded with the run (`/api/runs/{id}/design`).
- **The person's words are client data** (OD-39), so the gateway screens them with Presidio (ADR-0013).

## Consequences

- New package `blocks/floorplan` (`edp-floorplan`) with entry point `fp_design`. It has no new third-party dependency: ezdxf, which block 1 already uses.
- New domain pack `domain_packs/residential` with illustrative layout settings (OD-80).
- Console API:
  - `POST /api/designs/chat`;
  - `GET /api/runs/{id}/design` and `/plan.dxf`;
  - `/api/runs/{id}/model` serves the plan's 3D model;
  - `/api/blocks` lists each block's pipeline.
- Console:
  - a "Design a floor plan" button and a design chat;
  - a plan sheet with levels, and a 3D view;
  - a Plan tab with the review stop, the room schedule and totals.
- The MCP server exposes `fp_design` as a tool, like every registered block (ADR-0012).
- Phase B (built 2026-12-02) adds blocks `fp_checks`, `fp_structure` and `fp_report` after `fp_design`, with artifact kinds `plan_checks` and `slab_checks` (additive). The report reuses block 8's writers and fact checker (block 8's layout takes an optional title, rows and section names) and ends in the same sign-off and locked signed copy (OD-77). The slab check reuses block 6's CalculiX connector (OD-81).
- Phase C (built 2026-12-02) adds a second floor-plan pipeline, `fp_read` -> `fp_checks` -> `fp_structure` -> `fp_report`, on its own orchestrator (`checkpoints_floorplan_read.sqlite`): an uploaded floor-plan DXF is read into the same `floor_plan` contract, so the checks and the report are shared. The reader is code, not a model: layers, geometry and a flood fill (OD-82). Checks (rules, structure through block 6, a report through block 8) become blocks after `fp_design`. Reading floor-plan drawings becomes a path from block 1 to a `floor_plan`.

## Open items

- Floor-plan scope, schema and the layout's limits (rectangular footprints only, no L-shapes, no stair void in the slab): OD-79.
- The building code and every layout setting (wall thicknesses, door and corridor widths, window ratio, storey height): OD-80.
- The design chat has not run against a live model: the account had no credit on 2026-12-02 (OD-79).

## Sources

- Plan §1 (chat-driven orchestrator), §3 (contract), principle 1 (source locators); ADR-0001, ADR-0009, ADR-0010, ADR-0012, ADR-0013.
- OD-39, OD-63, OD-79, OD-80.
