# Floor plans (Release 1 extension, OD-79)

| | |
|---|---|
| Direction | Owner, 2026-12-02: create floor plans, not only base plates; create and read; every kind of check; create and edit by chat |
| Status | **Phases A, B and C built 2026-12-02**: design through chat, layout, drawing, 3D model, console; room and layout rules, slab check in CalculiX, fact-checked report with sign-off; reading floor-plan DXF drawings (PDF and scans not yet) |
| Decisions | [ADR-0014](../adr/0014-floor-plans-and-design-chat.md) (Proposed), OD-79, OD-80 |

Neither the plan nor the deck describes floor plans, so the scope, schema and phases here are the platform's own (OD-79).

## Phases

| Phase | What | Status |
|---|---|---|
| A | Design through chat: brief through the Model Gateway, deterministic layout, plan, DXF, 3D model, quantities, console design chat and plan views; each change a new run | **Built 2026-12-02** (scripted model only; live call refused for lack of account credit) |
| B | Checks: room and layout rules (pack, illustrative until OD-80), slab check in CalculiX (OD-81), a fact-checked report with block 8's writers and sign-off | **Built 2026-12-02** (beams and walls not checked) |
| C | Read floor-plan drawings (DXF, then PDF and scans) into a `floor_plan`, so phases A's views and B's checks apply to uploaded plans | **DXF built 2026-12-02** (OD-82); PDF and scans not started |
| D1 | Components: the plan as a building graph, component by component, with subcomponents and links | **Built 2026-12-14** (OD-84) |
| D2 | Dependencies and flows: what changes when a part changes; how people move through the plan; how load goes down to the ground (columns, beams, foundations inferred) | Not started |
| D3 | Design and build order: a construction sequence from the dependency and load graphs | Not started |
| D4 | Design intent: why each part is as it is, kept as constraints checked on every change | Not started |
| D5 | Domain knowledge: the residential pack as a rule base with clauses, units and what each rule applies to (the code itself is OD-80) | Not started |
| D6 | Verification and validation: requirements to rules, tests and evidence; cross-checks; validation on measured drawings | Not started |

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

## 2. Phase B (2026-12-02)

### What was built

| Piece | Files |
|---|---|
| Contract (additive): `plan_checks` (rule results with value, limit and sources; quantities) and `slab_checks` (panels with spans, load, deflection, thin-plate value, limit, margin) | `contracts/src/edp_contracts/artifacts/floor_plan.py`, `contracts/schemas/plan_checks.schema.json`, `slab_checks.schema.json` |
| Room and layout rules: areas, widths, doors, daylight, clear height, access (reachable, bedroom privacy, wet room per sleeping level, stair per level) | `blocks/floorplan/src/edp_floorplan/rules.py`, `domain_packs/residential/rules.json` (illustrative, OD-80) |
| Slab check: one panel per room under each slab, effective spans, C3D20R brick mesh solved in CalculiX through block 6's connector, Navier cross-check and fallback | `structure.py`, `domain_packs/residential/structure.json` (illustrative, OD-81) |
| Report: every figure a Run Store claim, fact-checked; DOCX and PDF from block 8's writers; sign-off stop and signed copy | `report.py`, `checks_blocks.py`; block 8 `layout.py` takes an optional title, rows and section names |
| Blocks `fp_checks`, `fp_structure`, `fp_report` on the floor-plan pipeline; `/api/runs/{id}/report.pdf` and `.docx` serve the floor-plan report | `checks_blocks.py`, `pyproject.toml` entry points, `orchestrator/src/edp_orchestrator/server.py` |
| Console: pipeline strip with the four floor-plan steps; Plan tab with the current stop (accept or sign off), rule results, slab table, report and signed-copy downloads | `console/src/components/PlanPanel.tsx`, `Pipeline.tsx`, `types.ts`, `styles.css` |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests` | 33 passed (11 new): the generated house meets every rule; narrow door, bedroom through a bedroom and no wet room fail; a room with no door is unreachable; Navier against the square-plate coefficient 0.00406 (within 0.2 %); panels per room, loads, limits and effective spans; thin-plate fallback; CalculiX within 0 to 8 % of the thin-plate solution; every report figure traced; a changed figure refused; the four blocks in order end in a sign-off stop; a slab past its limit stops for review |
| `uv run pytest orchestrator/tests/test_console_floorplan.py` | 4 passed: the chat's plan runs through all four blocks after the design is approved, stops for sign-off, and signing writes an intact signed copy served as PDF |
| CalculiX against the thin-plate solution | 4 × 4 m, 200 mm: +6.7 %; 4 × 6 m, 200 mm: +4.6 %; 3 × 9 m, 150 mm: +1.6 %; 5 × 5 m, 120 mm: +2.2 %; about 2 s per panel |
| Console in the browser pane (`var/fpcheck`, scripted model) | The edited flat stops at the rule checks: adding the study made the bathroom 1.37 m wide, below 1.5 m. The house runs through, signed off by "structural engineer": signed PDF and DOCX links, manifest hash, 50 of 50 rules pass, nine slab panels in CalculiX (smallest margin 12.3); no console errors |
| Report PDF | Three pages: title, draft line, rows, six sections and the claims table; 56 figures, all traced |

## 3. Phase C (2026-12-02)

### What was built

| Piece | Files |
|---|---|
| DXF reader: units, layer roles, levels, wall pieces (outlines or line pairs), openings (arcs, window lines), rooms by flood fill snapped to wall faces, sides of walls and openings, entrance; every element cites its entity handles | `blocks/floorplan/src/edp_floorplan/read.py`, `domain_packs/residential/reading.json` |
| Block `fp_read` and the reading pipeline (`fp_read` -> `fp_checks` -> `fp_structure` -> `fp_report`); upload with `pipeline=floor_plan_read`, `fp-` samples, `/plan.dxf` serves the uploaded drawing, a read plan is not changed through chat (409) | `block.py`, `orchestrator/src/edp_orchestrator/server.py` |
| Synthetic floor plans in three drawing styles with exact labels; accuracy suite | `eval/src/edp_eval/synth/floorplans.py` (`--floorplans N`), `eval/src/edp_eval/suites/floorplan_read.py` |
| Console: **Upload a floor plan**, the reading pipeline in the strip, "Review the reading" stop, "Read from" line, read-plan note in the design chat | `console/src/App.tsx`, `api.ts`, `components/PlanPanel.tsx`, `DesignChat.tsx`, `Pipeline.tsx` |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests/test_fp_read.py` | Passed: the house read back in all three styles (rooms, areas within 0.1 m², types, openings), every element's handles exist in the drawing, doors join the right rooms and the entrance opens outside, a drawing without a wall layer is refused naming its layers, a room name outside any room is flagged, a 6-drawing synthetic set reads completely, the block writes the plan and stops for review |
| `uv run pytest orchestrator/tests/test_console_floorplan.py` | 5 passed, including an uploaded DXF read, checked and reported, the uploaded drawing served back, 409 for chat on a read plan, 415 for a non-DXF and 422 for an unknown pipeline |
| `uv run python -m edp_eval.suites.floorplan_read` | 30 drawings (seed 2026) and 60 held-out drawings (seed 7): all read; footprints and levels right; rooms, doors and windows recall and precision 1.0; area error max 0.06 m² (synthetic data only) |
| Console in the browser pane | Sample `fp-b-001.dxf` (line-pair walls, metres) read into eight rooms, the reading stop accepted in the page, the rule check then stopped on the bathroom (1.20 m wide, below 1.5 m); 3D view of the read plan |

### First real drawing (2026-12-03)

A two-storey house from the Innerscene drawing library (CC0; downloaded with the owner's approval; kept out of
the repository), drawn by another tool in an office style: everything in one block, outside walls as outer and
inner face outlines, room names on `A-TEXT`, hatching on `A-WALL-PATT`, open-plan kitchen and landing, a ribbon
window across a partition, the stair only as UP / DN.

| Step | Result |
|---|---|
| First read, before changes | Footprint 5.75 x 3.31 m (should be 10 x 10), no rooms: the reader expected wall rectangles and a room-name layer |
| Reader changes (general rules, OD-82) | Face outlines paired into walls; pattern layers ignored; room names from general text layers; scale texts as level titles; open-plan spaces split by nearness into connected shares, outlined by their cells, linked (`open_links`, schema 0.2.0); ribbon windows split per room; stair from UP / DN marks |
| Read | Footprint 10 x 10 m (upper floor 14 x 10, flagged), "Ground floor" and "First floor" from the sheet, all 10 named rooms, 15 walls (8 outside), doors, entrance, windows |
| Rules | 48 of 49 pass; study glazing 0.098 against 0.10, on an approximate open-plan share (accepted at review) |
| Slab check | 10 panels in CalculiX, 24.7 s, smallest margin 5.4 (open-plan panels use their outline box: conservative) |
| Report | Gross 240 m², net 211 m², 61 figures traced; signed off; signed copy intact (9 hashes) |
| Check against an independent measurement | Walled rooms within 0.04 m²; net area per level 89.24 against 89.22 m² and 124.16 against 124.61 m² (net 213.4 m² after the half-cell correction) |
| Drawing variants | Same rooms read from the block or exploded, turned 90° and moved, turned 17° (`PLAN_ROTATED`), metres with and without units, centimetres, old-style `POLYLINE` |
| Independent review | Duplicate and two-line names, notes on text layers, scale notes in a plan, split shares, corner-touching outlines, several stair marks: fixed, each with a test |
| Regression | `test_reads_an_office_style_drawing` rebuilds this drawing style in code; both synthetic sets still 1.0 on rooms, doors and windows |

### Whole-app check on a two-storey plan (2026-12-08)

`fp-a-000.dxf` (two storeys, 11 rooms, stairs) taken through every console feature: read, rules, slab check,
report, audit trail, 3D model, upload, reject, review queue, sign-off and the signed copy. Ask and the design
chat were checked only for their "needs a model key" answers (no key in this clone).

| Found | Fixed |
|---|---|
| A window wider than `merge_gap_mm` (3.8 m against 3 m) split its wall in two, each 150 mm short, and the window ran past the end of the wall it was placed on (ground floor outside walls 46.5 m against 46.8 m) | Pieces are joined across a gap the openings fill, whatever its width (`read.py` `join`) |
| Where an inner wall meets an outer one, the inner wall's outline inside the outer wall was read as a short wall of its own, counted as outside | A piece wholly inside another is dropped; its handles stay on the wall that holds it (`_drop_inside`) |
| A 150 x 300 mm block of an outer wall between a door and a window was read along its short side, as a 150 mm wall across the outer one (3 of 102 drawings) | A rectangle that could be read either way is turned when, turned, it lines up with a wall of that thickness and, as read, with none (`_turn_short_pieces`) |
| The reader suite did not measure walls | `floorplan_read` reports wall length per level, outside and inside (`wall_length_ok`, `wall_length_error_max_mm`) and openings past their wall (`openings_off_wall`); 102 synthetic drawings: wall lengths exact on all 102 (28 before the fixes, worst 900 mm), no opening past its wall (23 before) |
| Report: "Not checked: Stair" twice, with no level | Each skipped panel names its level |
| Console: audit-trail records did not select their room; a room on another level was not shown | The record's room is selected and its level shown |
| Console: a reading stop opened on the design chat, which cannot change a read plan | Floor-plan stops open the Plan tab; a read plan opens on Plan |
| Console: the plan panel did not show the fact-check count or the skipped slab panels | Both shown |
| Console: "N to review" stayed after the stops were decided; "Hole axes 0" on a floor-plan model | Decided flags show as "N reviewed"; the button is hidden |
| Console: the reviewer typed at the reading stop was kept for the sign-off | The field starts empty at each stop |
| The console page was served without `Cache-Control`, so a browser kept an old console after a rebuild | The page is served with `no-cache` (`ConsoleFiles`); hashed assets unchanged |

Unchanged and working: rooms and areas as drawn (11 of 11), 17 openings, 50 rules pass, 9 slab panels in
CalculiX (smallest margin 10.4; stairs not checked, by setting), 56 of 56 figures traced, PDF, DOCX and DXF,
lineage (203 records) and OpenLineage, sign-off locks a copy that checks intact and refuses a second sign-off,
upload of the plan's DXF reads the same plan, a non-DXF is refused (415), reject empties the review queue.

## 4. Stage D1: components (2026-12-14, OD-84)

Owner direction 2026-12-14: a proper engineering drawing platform for floor plans, component by component, with
graph linkage, dependency and flow mapping, a design and build order, design intent, domain knowledge, and
verification and validation. Staged D1 to D6 (table above); D1 is the base the others build on.

### What was built

| Piece | Files |
|---|---|
| Contract (additive): `building_graph`, schema 0.1.0: components (kind, name, level, parent, the plan element, sizes, sources), links (relation, attributes), issues | `contracts/src/edp_contracts/artifacts/building_graph.py`, `contracts/schemas/building_graph.schema.json` |
| Builder: containment tree (building, outside, levels; rooms, walls and floor slab per level; solid parts and openings per wall; roof slab under the building); links `bounds`, `hosts`, `connects`, `lights`, `adjoins`, `opens_to`, `joins`, `rests_on`, `covers`, `rises_to`; junction kinds from the wall arms that meet (2 corner or inline, 3 tee, 4 cross); inconsistencies listed | `blocks/floorplan/src/edp_floorplan/components.py` |
| `fp_design` and `fp_read` write the graph beside the plan, with counts in their metrics; inconsistencies give an info flag `COMPONENT_GRAPH_ISSUES` | `blocks/floorplan/src/edp_floorplan/block.py` |
| Console: **Components** tab (tree, a card with sizes, links in plain words and sources, every name selects that part); the plan outlines the selected part and lightly its linked parts, walls can be clicked, and the plan turns to the part's level | `console/src/components/ComponentsPanel.tsx`, `FloorPlanView.tsx`, `App.tsx`, `types.ts`, `styles.css`, `polish.css` |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests/test_fp_components.py` | 6 passed: every plan element one component, one tree ending at the building, sources kept; each wall's solid parts and openings add up to its length; bounds, connects, lights, adjoins, rests_on, covers and rises_to against the plan; four corners per level; the plan read back from its own drawing gives the same graph; a broken plan lists each inconsistency and keeps the graph |
| Floor-plan, contract and console API tests | Passed with the new output |
| Console, `fp-a-000.dxf` | 2 levels, 11 rooms, 35 walls (52 solid parts), 17 openings, 3 slabs, 238 links, no issues. Inside wall L0.W2: bounds Living room and Hall, hosts a door, carries the Level 1 slab, meets four outside wall pieces in tees; selecting it outlines it with its rooms and door. The Level 1 stair: bounded by four walls, reached through one door, comes up from the ground-floor stair; the plan turns to Level 1. No console errors |
| `fp-b-001.dxf` (demo Act 4) | 1 level, 8 rooms, 23 walls (38 solid parts), 15 openings, 2 slabs, 169 links, no issues |

### Limits

- A slab rests on every wall of the level below; which walls bear load is stage D2's (OD-84).
- No columns, beams, foundations or stair flights: the plan has none yet.
- Inconsistencies are noted, not stopped on; stage D6 decides which stop a run.

## Pending (all phases)

- PDF and scanned plans through the vision model (needs model credit); walls at an angle, curved walls, L-shaped rooms; dimension cross-checks; real floor-plan drawings (OD-7, OD-82).
- Beams, walls, bending, shear and long-term deflection (OD-81); the rules and loads of a chosen code (OD-80).

- A live design-chat run once the OpenAI account has credit; then a short rehearsal of create, change and accept.
- Phase B checks and phase C reading (above).
- Layout limits listed in OD-79: rectangular footprints only, every room off the corridor, no stair void, centred doors.
- A console end-to-end (Playwright) test of the design chat.
