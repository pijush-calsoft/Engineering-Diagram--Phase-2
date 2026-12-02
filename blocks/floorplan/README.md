# Floor plans: `edp-floorplan` (block `fp_design`)

Design a floor plan through chat, and get the plan, its drawing and a 3D model (OD-79; [ADR-0014](../../docs/adr/0014-floor-plans-and-design-chat.md)). Phase A of floor plans: checks and reading floor-plan drawings come next.

## How it works

1. **Design chat** (`chat.py`):
   - The person's words go to the text model through the Model Gateway, as client data (OD-39).
   - The model writes a `PlanBrief` (contract `floor_plan_brief`): footprint, storeys, rooms with target areas, optional fixed sizes and sides, and every assumption it made.
   - To change a plan, the current brief goes to the model as data, and it returns the whole changed brief with a list of changes.
2. **Layout check before any run** (`layout.py`):
   - The layout lays the brief out. If it cannot, its reasons go back to the model once.
   - If it still cannot, the person is told why and nothing runs.
3. **Block `fp_design`** (`block.py`) lays the brief out and writes:
   - `floor_plan`: levels, wall centrelines, doors and windows on walls, room polygons with net areas, slabs, in mm, each element with source locators;
   - `dxf` (`drawing.py`): a dimensioned drawing, one plan per level, with layers `A-WALL`, `A-DOOR`, `A-GLAZ`, `A-AREA-IDEN`, `A-ANNO-DIMS` and `A-ANNO-TTLB`; the entity handles of every element are kept in the plan;
   - `plan_model` (`model3d.py`): boxes for the walls (openings cut) and floor slabs, z up, for the console viewer.

   Quantities (`quantities.py`): the room schedule, gross and net areas, wall lengths, doors, windows and glazing, in the block's metrics.

   The run stops for review when the brief carries assumptions or the layout changed something.

## Layout

- **Footprint:** rectangular.
- **Rows:**
  - Up to 2 rooms on every level: one row of rooms joined door to door.
  - Otherwise two rows with a corridor along the width. Every room opens onto the corridor, and the entrance is at the corridor's west or east end (a south or north entrance opens into the living room).
- **Shared across storeys:** the row split, so corridor walls and the stair line up.
- **Room widths:** fixed widths are kept; the other rooms share the rest in proportion to their target areas, never below a door's width.
- **Windows:** sized by the window-to-floor ratio on outside walls, and narrowed or dropped where a door takes the wall.
- **Settings:** from `domain_packs/residential/layout.json`, all illustrative (OD-80).

Limits are listed in OD-79: no L-shapes, no room reached through another, no stair void.

## Run it

- **Console:** **Design a floor plan**, then describe it in the design chat. Needs `OPENAI_API_KEY` with account credit.
- **API:**
  - `POST /api/designs/chat {message, run_id?, history}` (`run_id` changes that plan);
  - `GET /api/runs/{id}/design` and `/plan.dxf`;
  - `/api/runs/{id}/model`.
- **Tests:** `uv run pytest blocks/floorplan/tests orchestrator/tests/test_console_floorplan.py`. They use a scripted model and make no provider call.
