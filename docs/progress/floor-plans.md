# Floor plans (Release 1 extension, OD-79)

| | |
|---|---|
| Direction | Owner, 2026-12-02: create floor plans, not only base plates; create and read; every kind of check; create and edit by chat |
| Status | **Phase A built 2026-12-02**: design through chat, layout, drawing, 3D model, console. Phase B (checks) and phase C (reading floor-plan drawings) not started |
| Decisions | [ADR-0014](../adr/0014-floor-plans-and-design-chat.md) (Proposed), OD-79, OD-80 |

Neither the plan nor the deck describes floor plans, so the scope, schema and phases here are the platform's own (OD-79).

## Phases

| Phase | What | Status |
|---|---|---|
| A | Design through chat: brief through the Model Gateway, deterministic layout, plan, DXF, 3D model, quantities, console design chat and plan views; each change a new run | **Built 2026-12-02** (scripted model only; live call refused for lack of account credit) |
| B | Checks: room and layout rules (pack, illustrative until OD-80), slab and beam checks through block 6, a fact-checked report through block 8 with sign-off | Not started |
| C | Read floor-plan drawings (DXF, then PDF and scans) into a `floor_plan`, so phases A's views and B's checks apply to uploaded plans | Not started |

## 1. Phase A (2026-12-02)

### What was built

| Piece | Files |
|---|---|
| Contract (additive): `floor_plan_brief`, `floor_plan`, schema 0.1.0 | `contracts/src/edp_contracts/artifacts/floor_plan.py`, `contracts/schemas/floor_plan*.schema.json` |
| Layout (deterministic): one row or two rows and a corridor, doors, entrance, windows by ratio, stair lined up across storeys, opening overlap pass, reasons for an impossible brief | `blocks/floorplan/src/edp_floorplan/layout.py`, `geometry.py` |
| Block `fp_design` 0.1.0: plan, DXF (layers, dimensions, entity handles), 3D mesh, quantities; review stop on assumptions or layout changes | `block.py`, `drawing.py`, `model3d.py`, `quantities.py` |
| Design chat through the gateway: `PlanBrief` as structured output, edits from the current brief, one retry with the layout's reasons | `chat.py` (prompt `fp-design-chat-1`) |
| Illustrative layout settings | `domain_packs/residential/layout.json` (OD-80) |
| Floor-plan pipeline in the console API: own orchestrator and checkpoints; `POST /api/designs/chat`, `GET /api/runs/{id}/design`, `/plan.dxf`; `/model` serves the plan mesh; `/api/blocks` names each block's pipeline; RunRecord holds an upload or a design turn | `orchestrator/src/edp_orchestrator/server.py` |
| Console: "Design a floor plan", design chat, plan sheet with levels and door swings, 3D view, Plan tab (review, room schedule, totals, DXF download) | `console/src/components/DesignChat.tsx`, `FloorPlanView.tsx`, `PlanPanel.tsx`, `App.tsx`, `api.ts`, `types.ts`, `styles.css` |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests` | 22 passed: layout fit and no overlaps, sides and fixed widths kept, every room has a door to the hall, windows on outside walls, openings do not overlap, two storeys with the stair in the same place, one-row studio, impossible briefs give reasons, target shortfall flagged, deterministic; DXF layers, units and handles; mesh bounds; quantities; block outputs and review stop; chat create, edit, retry and question paths against a scripted model |
| `uv run pytest orchestrator/tests/test_console_floorplan.py` | 4 passed: pipeline listed; chat creates a plan, review approves it, an edit is a new run with a 4 m kitchen, the conversation and both runs survive a restart; questions and refused briefs start no run; 400, 404 and 503 answers |
| Console in the browser pane | Three plans seeded through a scripted model (`var/fpcheck`): a flat, its edit (kitchen 4 m, study added) and a two-storey house. Plan sheet, door swings, entrance, windows, Plan tab with review and schedule, both levels with the stair aligned, 3D model; no console errors |
| Live design chat with the configured key | The call reached OpenAI and was refused: HTTP 429 "no credits remaining" on every model (`python -m edp_gateway check`). The console showed the failure; the message now says to check the account's credit |
| `npm run build` | Passed (type check and bundle) |

### Pending

- A live design-chat run once the OpenAI account has credit; then a short rehearsal of create, change and accept.
- Phase B checks and phase C reading (above).
- Layout limits listed in OD-79: rectangular footprints only, every room off the corridor, no stair void, centred doors.
- A console end-to-end (Playwright) test of the design chat.
