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
| D2 | Dependencies and flows: what changes when a part changes; how people move through the plan; how load goes down to the ground (columns, beams, foundations inferred) | **Built 2026-12-14** (OD-85) |
| D3 | Design and build order: a construction sequence from the dependency and load graphs | **Built 2026-12-14** (OD-86) |
| D4 | Design intent: why each part is as it is, kept as constraints checked on every change | **Built 2026-12-14** (OD-87) |
| D5 | Domain knowledge: the residential pack as a rule base with clauses, units and what each rule applies to (the code itself is OD-80) | **Built 2026-12-15** (OD-88) |
| D6 | Verification and validation: requirements to rules, tests and evidence; cross-checks; validation on measured drawings | **Built 2026-12-16** (OD-89); measured drawings still to come |
| D7 | Cooperative design: the engine, the model and the person propose; the engine validates, verifies and disposes of each; foresight over combinations; the person decides | **Built 2026-12-16** (OD-90); live model run still to come |
| D8 | 3D spatial awareness: Pascal Editor's code vendored and used; stairs, openings, headroom and walking routes in 3D; Pascal's results and the platform's compared | **Built 2026-12-16** (OD-91); editing in 3D and IFC: D9 |
| D9 | Editing in 3D, round trip: Pascal's editor in the console; each edit read back into the plan, disposed of by the D7 engine and, once accepted, run as a change; IFC out and in through Pascal's converter | **Built 2026-12-17** (OD-92) |
| D10 | Freer layouts: corners left out (L-shaped plans and rooms), rooms entered through rooms, doors placed where their swings keep clear; Pascal's plan geometry and door keep-out ported | **Built 2026-12-18** (OD-93) |

## 1. Phase A (2026-12-02)

### What was built

| Piece | Files |
|---|---|
| Contract (additive): `floor_plan_brief`, `floor_plan`, schema 0.1.0 | `contracts/src/edp_contracts/artifacts/floor_plan.py`, `contracts/schemas/floor_plan*.schema.json` |
| Layout (deterministic): one row or two rows and a corridor, doors, entrance, windows by ratio, stair lined up across storeys, opening overlap pass, reasons for an impossible brief | `blocks/floorplan/src/edp_floorplan/layout.py`, `geometry.py` |
| Block `fp_design` 0.1.0: plan, DXF (layers, dimensions, entity handles), 3D mesh, quantities; review stop on assumptions or layout changes | `block.py`, `drawing.py`, `model3d.py`, `quantities.py` |
| Design chat through the gateway: `PlanBrief` as structured output, edits from the current brief, one retry with the layout's reasons | `chat.py` (prompt `fp-design-chat-1`; `-2` from D10) |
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

- A slab `rests_on` every wall of the level below: that link is geometry. Which walls carry how much is stage D2's load path (§5).
- No stair flights in the graph; D2 infers beams, columns and foundations in its own artifact, not as graph components.
- Inconsistencies are noted, not stopped on; stage D6 decides which stop a run. (D6: a disagreement between results stops the run, `CROSS_CHECK_FAILED`; the component notes stay information, §9.)

## 5. Stage D2: load path, routes and dependencies (2026-12-14, OD-85)

### What was built

| Piece | Files |
|---|---|
| Contract (additive): `building_flows`, schema 0.1.0: inferred members, slab panels, loads per part, load transfers, the load balance, routes, door use, dependencies, impact, notes and assumptions | `contracts/src/edp_contracts/artifacts/building_flows.py`, `contracts/schemas/building_flows.schema.json` |
| Load path, top storey down: each room's slab panel (self weight, finishes, imposed load from `structure.json`) goes one way to its two long walls when the room is at least twice as long as wide, else two ways (triangles on the short walls, trapezoids on the long); a room edge with walls along under half of it gets a beam; each wall's own weight and load go to the walls under it, or to a beam when under 90 % of it has wall below; a beam end with no wall under it gets a column, carried down to a wall or a pad foundation; ground-floor walls stand on strip foundations; a lintel over every opening; applied load checked against the foundations | `blocks/floorplan/src/edp_floorplan/flows.py` |
| Routes: door to door across rooms from the entrance, open links between room centres, a stair adding the pack's flight length; a route avoids bedrooms, bathrooms and WCs where another way exists; unreachable rooms, routes that must pass a private room and routes over a placeholder 30 m are noted; how many routes use each door | `flows.py` |
| Dependencies: from the graph (a wall sets its rooms' edges and hosts its openings, walls that meet, a door is a way into its rooms, a window lights its room, a room sets a slab span, stairs) and from the flows (load and support along every transfer, doors and rooms on each route, a lintel for its opening); impact: a part's direct dependants, then everything further down the load path | `flows.py` |
| Pack file `flows.json` (illustrative): masonry density, one-way ratio, edge and wall-support shares, footing and pad drawing sizes, lintel bearing, private room types, stair flight length, the route note | `domain_packs/residential/flows.json` |
| `fp_design` and `fp_read` write the flows beside the graph with a summary in their metrics; notes give an info flag `FLOW_NOTES`; without `flows.json` or `structure.json` the run says `FLOWS_SKIPPED` | `blocks/floorplan/src/edp_floorplan/block.py` |
| Console: the Components tab has three views. **Parts** (the D1 tree). **Loads**: the balance, where the load path needed help, inferred members, walls by load per metre, the assumptions. **Routes**: every room's route and distance, notes, the busiest doors. The plan draws beams, columns, footings and pads in Loads, and the selected room's route in Routes. Each card adds the part's load, what it carries and where it passes it, its route from the entrance, and what a change to it reaches. Rooms with the same name on two levels are named with their level | `console/src/components/FlowsViews.tsx`, `ComponentsPanel.tsx`, `FloorPlanView.tsx`, `App.tsx`, `types.ts`, `styles.css` |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests/test_fp_flows.py` | 8 passed: applied load equals what reaches the foundations and every wall, beam, column and slab passes on exactly what it holds; each ground wall's footing carries its whole load; a lintel over each opening; one-way and two-way spans by the 2:1 ratio, the floor over the stair left open, the roof lighter than a floor; an upper wall with no wall under it stands on a beam, and with that beam's walls taken away columns carry it to pad foundations in balance; every room reached from the entrance through doors that join its route's spaces, upstairs by the stair; private rooms named when no route avoids them, a room with no door unreachable; impact of the roof reaches the walls under it and their footings; a read plan gives the same flows as its design; the block writes the flows, or says `FLOWS_SKIPPED` without `flows.json` |
| Console, `fp-a-000.dxf` | 3477 kN from walls, floors and roof reaches the foundations as 3477 kN; the ground slab puts 980 kN on the ground. Two upper walls (L1.W15, L1.W16) have no wall under them: beams B1 (81.8 kN, half to L0.W1 and half to L0.W2) and B2. 16 strip foundations drawn as dashed footings. Routes: living room 6.5 m straight in; upstairs bathroom 32.0 m by the stair and the upper hall, drawn on Level 1; two upstairs routes over the 30 m note. No console errors |
| `fp-b-001.dxf` (demo Act 4) | 1327 kN in balance, 23 strip foundations, 15 lintels, no beams or columns, 8 routes (longest 11.2 m), no notes |

### Limits

- A first screen, not a design: characteristic loads, rooms as their bounding rectangles, no continuity over supports, beam and column self weight left out, a beam's load split evenly between its ends, no wind or other lateral load.
- Every `flows.json` value is illustrative (OD-80), including masonry density and footing sizes; the 30 m route note is not an escape-distance rule.
- Members are inferred, not designed: no sizes beyond drawing sizes, no checks on them (OD-81).
- Routes run room centre and door centre in straight lines; furniture and door swings are not considered.

## 6. Stage D3: design and build order (2026-12-14, OD-86)

### What was built

| Piece | Files |
|---|---|
| Contract (additive): `build_sequence`, schema 0.1.0: tasks (part, stage, step, what each comes after and why, quantity, duration, start, finish, float, critical), stages, total days, critical path, design phases, design loops, notes, assumptions | `contracts/src/edp_contracts/artifacts/build_sequence.py`, `contracts/schemas/build_sequence.schema.json` |
| Build order: one task per part; each after whatever carries its load (the stage D2 transfers read upwards) and after the pack's site conventions, each of which can be turned off (ground slab after the foundations; walls and columns on their floor slab; a slab after the lintels in the walls under it; doors and windows once the roof is on; fit-out once a room's walls, doors, windows and the slab over it are in); curing waits after slabs and foundations; a loop is reported and broken | `blocks/floorplan/src/edp_floorplan/sequence.py` |
| Schedule: durations from quantities (m, m²) over placeholder rates; earliest start and finish with a crew for every task that can start; latest finish, float and the critical path; stages (setting out, foundations, ground slab, each storey's walls and columns and the slab over it, doors and windows, fit-out) checked against the links | `sequence.py` |
| Design order: six conventional phases (spaces, enclosure, openings, floors and roof, load path, foundations), each with what it decides and its components; loops where a later phase's dependencies send the design back to an earlier one, counted with an example | `sequence.py` |
| Pack file `sequence.json` (illustrative): conventions, curing waits, output rates | `domain_packs/residential/sequence.json` |
| `fp_design` and `fp_read` write it beside the flows with a summary in their metrics; notes give `SEQUENCE_NOTES`; without `sequence.json` the run says `SEQUENCE_SKIPPED` and keeps the flows | `blocks/floorplan/src/edp_floorplan/block.py` |
| Console: **Build** view in the Components tab: a day slider (the plan draws what is not yet built faintly, members included), stages with their tasks and days, the critical path, the design phases and loops, the assumptions; every card gains a **Built** section (stage, days, float, what it waits for and why, with curing waits) | `console/src/components/BuildView.tsx`, `ComponentsPanel.tsx`, `FlowsViews.tsx`, `FloorPlanView.tsx`, `App.tsx`, `types.ts`, `styles.css` |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests/test_fp_sequence.py` | 7 passed: every wall, opening, room, slab and inferred member built by one task, each after the parts that carry it (earlier step, finished before it starts); every task starts after each predecessor's finish plus its curing wait, float zero exactly on critical tasks, the critical path linked from setting out to the last finish; stages in site order with no task waiting on a later stage; the ground slab after every foundation, upper walls on their slab with a 7-day wait, doors after the roof, rooms after their walls; turning off "openings after roof" lets doors start sooner; every part in one design phase, loops only backwards, floors to enclosure by load; a made-up loop reported with every task still placed; a read plan gives the same order; the block writes it, or says `SEQUENCE_SKIPPED` |
| Console, `fp-a-000.dxf` | 102 tasks in 9 stages, about 44.4 days. Critical path: setting out, the strip foundation under L0.W1, ground slab, L0.W2, its door lintel, Level 1 slab, L1.W3, its lintel, roof, door L0.D3, living-room fit-out. At day 20: 44 of 102 tasks done, the Level 1 slab under way, every Level 1 wall drawn faint. Outside wall L0.W1's card: built days 15.6 to 18.2, after its footing (3 days to cure) and the ground slab (7 days). No console errors |
| `fp-b-001.dxf` (demo Act 4) | 87 tasks in 7 stages, about 23.4 days, no notes |

### Limits

- An order, not a programme: placeholder rates and curing waits, unlimited crews, no weather, procurement, inspections or services (OD-80).
- Each wall is one task (no lifts or courses); a lintel is set after its whole wall; beams under walls above are cast with the storey under them. Since stage D6 the pieces of one wall line are built one after another (§9), which lengthens the figures above (`fp-a-000.dxf`: 44.4 to 45.7 days).
- Design phases are a convention to show loops; edits are not yet held to them (stage D4, design intent).

## 7. Stage D4: design intent (2026-12-14, OD-87)

### What was built

| Piece | Files |
|---|---|
| Contract (additive): `design_intent`, schema 0.1.0: intents (statement, reason, origin, kind, the parts it is about, a check with its parameters, whether it holds here, expected and measured, the brief row or pack setting it comes from) and, for a change, what became of the earlier plan's intents | `contracts/src/edp_contracts/artifacts/design_intent.py`, `contracts/schemas/design_intent.schema.json` |
| Intents from **the brief** (footprint, storeys, each room asked for, its area, fixed width or depth, side), **the pack's rules** (least area and width, door widths, daylight) and **the plan as it stands** (every room reached from the entrance, without passing through a private room; the stair rising to the storey above; each upper wall on the wall under it; no more walls on beams than now; no columns; load in balance). Checks name parts as a person would, so they survive a new layout | `blocks/floorplan/src/edp_floorplan/intent.py` |
| Change check: each intent the earlier plan kept, run on the new plan: kept, broken, changed or dropped by the request, gone (with why), new | `intent.py` (`compare`) |
| `fp_design` and `fp_read` write it with a summary in their metrics; a broken intent stops the run (`INTENT_BROKEN`, review); intents the plan does not meet are noted (`INTENTS_NOT_MET`); an unreadable earlier intent is noted (`PREVIOUS_INTENT_UNREAD`) | `blocks/floorplan/src/edp_floorplan/block.py` |
| The design chat passes the earlier run's intent to the run it starts (`previous_intent`) | `orchestrator/src/edp_orchestrator/server.py` |
| Console: **Intent** view in the Components tab (against the earlier plan; every intent by source, those not holding first, each selecting its part); a **Meant to** section on every card; plain titles for the three flags | `console/src/components/IntentView.tsx`, `ComponentsPanel.tsx`, `FlowsViews.tsx`, `PlanPanel.tsx`, `App.tsx`, `types.ts`, `styles.css` |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests/test_fp_intent.py` | 7 passed: intents from all three sources, traced to the brief row or pack setting, all holding on the plan they came from; a wall over a wall named by the rooms it separates; a house 1 m wider keeps every intent but the footprint (changed as asked); facing the living room north breaks its area (39.8 to 25.6 m²) and marks its side changed as asked; 8 m wide breaks the dining room's least area; a third bedroom upstairs puts a second wall on a beam; dropping the WC marks it dropped as asked and what was about it gone, nothing broken; only intents that held are carried into a change; a read plan keeps every rule and plan intent; the block stops on a broken intent and goes on, saying so, when the earlier intent cannot be read |
| `orchestrator/tests/test_console_floorplan.py` | The design-chat change gets the first run's intent: the kitchen's room kept, its new fixed width new |
| Console, a design and a design-chat change with a stand-in model (living room to the north, a third bedroom) | The change stopped for review, titled "Breaks what the earlier plan kept": the living room's 32 m² (39.8 to 24.4 m²) and a second wall on a beam. Intent view: 79 intents, 78 hold; 2 broken, 1 changed as asked, 1 no longer applies, 11 new, 66 kept. Selecting the living-room intent selects the room on the plan; its card lists 8 intents with their reasons. No console errors |

### Limits

- Intents change only through the brief; a person cannot yet add, waive or edit one directly, and the plan's own intents bind without a person confirming them.
- A room is matched by its name and storey: renaming a room, or moving it to another storey, reads as one dropped and one new.
- Only the design chat passes an earlier intent; a re-read of a corrected drawing is not yet compared with the earlier reading.

## 8. Stage D5: domain knowledge (2026-12-15, OD-88)

### What was built

| Piece | Files |
|---|---|
| Pack file `knowledge.json` (no values of its own): the code status (none chosen, OD-80); room types (name, habitable, private, wet, how lit); rules (title, category, what they apply to, quantity, unit, comparison, reason, clause, reference); every setting of every other pack file (unit, meaning, the stages that use it, a reference where the file already compared it with a code); relations between files | `domain_packs/residential/knowledge.json` |
| Contract (additive): `domain_knowledge`, schema 0.1.0: the rule base applied to a plan (each rule's value and the parts it applies to), settings, relations worked out, room types, notes. `RuleResult` gains `category`, `why`, `clause` | `contracts/src/edp_contracts/artifacts/domain_knowledge.py`, `floor_plan.py`, `contracts/schemas/` |
| Rule base checks: values nothing describes, descriptions of nothing, units against key names, unknown room types, habitable types with no least area, relations evaluated on the values (a small arithmetic and comparison language, nothing else allowed) | `blocks/floorplan/src/edp_floorplan/knowledge.py` |
| `fp_design` and `fp_read` write it; a broken relation stops the run (`PACK_INCONSISTENT`), other notes are info (`KNOWLEDGE_NOTES`), no `knowledge.json` gives `KNOWLEDGE_SKIPPED`. `fp_checks` gives every rule result its reason; rule intents (stage D4) give the pack's reason | `block.py`, `checks_blocks.py`, `rules.py`, `intent.py` |
| Console: **Rules** view in the Components tab (code status, notes, relations between files, rules by category and family with values and the parts they apply to, room types, settings); a **Rules** section on every card; failed rules in the Plan tab say why | `console/src/components/RulesView.tsx`, `ComponentsPanel.tsx`, `FlowsViews.tsx`, `PlanPanel.tsx`, `App.tsx`, `types.ts`, `styles.css` |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests/test_fp_knowledge.py` | 6 passed: the residential pack describes every value and gives no notes; no rule cites a clause; relations hold on the values (900 ≥ 800, 2800 ≥ 2400; private types bathroom, bedroom, WC); a value compared with EN 1991-1-1 keeps it as a reference; rules name the plan's bedrooms, doors, entrance, levels and daylit rooms; a 750 mm drawn door and a private list without the WC are each found; an undescribed setting, a described setting that is gone, a wrong unit, an unknown room type, an undescribed rule and a habitable type with no least area are each found; rule results and rule intents carry the reason; the block stops on a contradicting pack and runs on, saying so, without `knowledge.json` |
| Console, `fp-a-000.dxf` read, approved, checked | Rules view: 23 rules and 50 settings, all illustrative, no code chosen, 17 of 17 relations hold; least area shown once with its reason and a line per room type (bedroom: at least 7.5 m², 3 parts). A bedroom's card lists its 5 rules. All 50 rule results in `plan_checks` carry category and reason. No console errors |

### Limits

- No building code: every clause is empty and every value illustrative (OD-80). The rule base is ready to take clauses when one is chosen.
- Rule values stay in `rules.json`; `knowledge.json` describes them. Moving them in would make one file the rule base but change every rule locator.
- Only the residential pack has a rule base; the report does not yet print rule reasons.

## 9. Stage D6: verification and validation (2026-12-16, OD-89)

*Verification*: does a run meet the requirements, on its own evidence, and do its results agree with one another? *Validation*: does a plan read from a drawing give the same analysis as the plan the drawing was made from?

### What was built

| Piece | Files |
|---|---|
| Requirements register: 13 requirements (10 on the design, 3 on the platform), each with the evidence a run gives for it (rule results by family, slab panels, the load balance, load-path, build-order and rule-base notes that must be absent, intent changes that must not be broken, the rule base's relations, cross-checks) and the tests that verify that evidence | `domain_packs/residential/requirements.json` |
| Contract (additive): `verification`, schema 0.1.0: each requirement with its verdict (met, not met, checked elsewhere, not applicable) and evidence; each cross-check with what it compared | `contracts/src/edp_contracts/artifacts/verification.py`, `contracts/schemas/` |
| Ten cross-checks, each recomputing one result from another: graph parts against the plan; every result about the same plan; floor area against the rooms; load put on against load at the foundations, and against the transfers into them; every part built by one task; every task after what it waits for, plus curing; a rule result for every part each rule names; every part named by an intent or rule in the graph; every element traced to a source; the slab solver within 15 % of the thin-plate solution | `blocks/floorplan/src/edp_floorplan/verify.py` |
| `fp_verify`, a new block between the slab check and the report in both floor-plan pipelines. A failed cross-check stops the run (`CROSS_CHECK_FAILED`, review): the platform contradicts itself. Requirements not met are information (`REQUIREMENTS_NOT_MET`), since the rule, slab and intent failures behind them already stop the run where they are found. A pack without requirements runs the cross-checks only (`REQUIREMENTS_SKIPPED`) | `checks_blocks.py`, `orchestrator/src/edp_orchestrator/server.py`, `blocks/floorplan/pyproject.toml` |
| Validation suite: reads each drawing of a labelled set and runs every analysis on both the read plan and the label's plan, then compares graph, load path, build order, intent, rules, slabs, requirements and cross-checks. Walls are compared as straight wall lines, so one wall drawn in pieces and the same wall drawn whole agree | `eval/src/edp_eval/suites/floorplan_vv.py` |
| Fix found by the validation: one wall drawn in pieces was built faster than the same wall whole, because unlimited crews built the pieces side by side. Site convention `one_crew_per_wall_line` (on by default) builds and digs the pieces of one wall line one after another | `sequence.py`, `domain_packs/residential/sequence.json` |
| Console: **Verification** in the pipeline; in the Plan tab, the requirements with their verdicts (open one for its evidence and its tests) and the cross-checks with what each compared | `console/src/components/VerificationView.tsx`, `PlanPanel.tsx`, `Pipeline.tsx`, `types.ts`, `styles.css` |

Which flags stop a run, as of D6: rule failures (`RULE_FAILED`), slab deflection over its limit, a broken intent (`INTENT_BROKEN`), a pack that contradicts itself (`PACK_INCONSISTENT`), results that disagree (`CROSS_CHECK_FAILED`) and the report sign-off. The component, load-path, build-order and knowledge notes stay information; each is evidence for a requirement, so a note that matters shows there as "not met".

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests/test_fp_verify.py` | 5 passed: the ten cross-checks hold on the generated house and on its drawing read back; nine design requirements are met, the change requirement is not applicable and the reading requirement is left to the suite; each of nine edits (a part gone from the graph, the area total, the foundation load, a task gone, a task moved early, a rule result gone, another plan's result, a slab solver off by double, a room with no source) fails its own cross-check and no other (a task gone also fails the order check, since what waited for it waits for nothing); a failed rule and a broken intent make their requirements not met with the failing evidence named; every test the register names exists; the block writes the verification, stops for review on a disagreement and runs without requirements, saying so |
| `uv run pytest eval/tests/test_eval_floorplan_vv.py` | 2 passed: all 12 synthetic drawings read and agree with their labels on every comparison; 8 of them draw an exterior wall in pieces that reads back as one, with the same wall lines and the same build days |
| `uv run python -m edp_eval.suites.floorplan_vv --golden eval/golden/data/floorplans` | 12 drawings, 12 read, 12 agree. Before the wall-line convention the same run found 8 build orders 0.9 to 2.0 days apart |
| A cross-check on the design chat's 2-bed flat (orchestrator test) | First caught a ground slab 0.01 day "early". The cause was rounding: days are published to two decimals. The order check now allows 0.01 day |
| Console, `fp-a-000.dxf` read, approved | Pipeline shows Verification done; Plan tab: 11 requirements met, 0 not met, 2 checked elsewhere or not applicable; 10 of 10 cross-checks agree (320 order links, 163 named parts, 115 sources compared); reachability lists 15 pieces of evidence. No console errors |

### Limits

- The labels are synthetic: the plans the drawings were made from, not measured buildings. The suite runs unchanged on any labelled folder; measured drawings with their own surveyed plans are still needed (OD-7, OD-82).
- The design requirements stand on illustrative rules (OD-80); the register is the platform's, not a client's.
- A requirement's evidence is what one run gives; requirements on changes are only judged on change runs, and the reading requirement only by the suite.
- The report does not yet print the verification.

## 10. Stage D7: cooperative design (2026-12-16, OD-90)

**AI proposes, the engine disposes, the person decides.** The model never decides and never draws: a proposal is a short list of edits to the brief, and a deterministic engine judges each on the whole design. What the person asked for at the start is kept: a value they stated is never changed without them.

### The flow

1. *Find.* The engine assesses the current plan: layout, every D1 to D6 analysis, verification, and the plan's intent against the project's first plan. It lists findings (rule failures with the room and rule, target areas not met, space with no room, unsupported walls, slabs over their limit, routes through private rooms, requirements not met) and 16 measures in three tiers: *must* (cross-checks, must-requirements, intents, the first plan's intents), *should* (rules, area shortfall, layout notes, unassigned space, should-requirements, private passes, slab margin) and *cost* (floor area, build days, beams and columns, foundation load, longest route).
2. *Propose.* From three sources. The **engine** answers each finding (grow or move a room, give unassigned space to a room, turn a room to an outside wall for daylight, add a WC, move a room over the walls below, shorten a span) and explores the footprint and entrance. The **model** gets a grounding context built deterministically: the starting request and stated values, the brief, what is fixed, findings and measures, the rule base with each rule's reason, each room with what it adjoins, the load path's beams and columns, the engine's own proposals and paths, and the ids it may cite. It proposes at most 4, each citing what it stands on. The **person** types edits.
3. *Dispose.* Each proposal is applied, laid out and analysed in full (about 0.1 s each), then judged by the published policy R0 to R7 (OD-90): grounded, readable, nothing fixed changed, can be laid out, results agree, no must-requirement lost, no intent broken, better on something. Survivors are *approved* when better or equal on every measure, otherwise *referred* with their gains and costs; anything that changes a stated value is referred, never approved. Each disposition shows the measure deltas, the parts of the building graph it reaches, and the rule behind the decision. Proposals another one beats on every measure are hidden.
4. *Look ahead.* Foresight searches combinations of the moves (beam 4, depth 2, 12 moves; repeats, fixed values, briefs already seen and layouts that fail are pruned) and disposes of each multi-step path against the current plan. Only paths the engine would not reject are shown, best first.
5. *Decide.* The person fixes values (no proposal may change them), sets proposals aside, takes edits or whole paths (the next round is computed on what is taken, with the combination disposed of as a whole) and accepts. Accepting disposes once more, as the person's own change, and starts a new run as a change of the current one, so D4's intent check and D6's verification run on it; assumptions about values the person accepted are dropped. A design-chat change is disposed of the same way and the chat reply shows the engine's decision.

### What was built

| Piece | Files |
|---|---|
| Edit grammar, findings, engine proposals, policy, dispositions, stated values, grounding context | `blocks/floorplan/src/edp_floorplan/proposals.py` |
| Foresight: beam search over edit combinations | `blocks/floorplan/src/edp_floorplan/foresight.py` |
| Grounded model proposer (`PROPOSE_INSTRUCTIONS`, typed output through the Model Gateway) | `blocks/floorplan/src/edp_floorplan/chat.py` |
| Contract (additive): `design_proposals`, schema 0.1.0 | `contracts/src/edp_contracts/artifacts/design_proposals.py`, `contracts/schemas/` |
| `POST /api/designs/{run}/proposals` (fixed, set aside, taken, the person's edits, ask the model, depth) and `POST /api/designs/{run}/accept`; read plans get 409; design-chat changes disposed of by the engine; the design history records the source, edits, reviewer and decision | `orchestrator/src/edp_orchestrator/server.py` |
| Console: Proposals in the Design chat tab (also without a model connection) | `console/src/components/Proposals.tsx`, `DesignChat.tsx`, `api.ts`, `types.ts`, `styles.css` |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests/test_fp_proposals.py` | 6 passed: the grammar applies, describes and round-trips through `diff`, and refuses what it cannot read; stated and assumed values told apart; R0 (no citation, a made-up one), R1, R2 and R3 each reject; a stated value is never approved; the same inputs give the same digest; the best foresight path is better than the current plan at every step and approved; fixing the footprint removes its moves from the list and the tree; the model receives the grounding context and its ungrounded proposals are rejected |
| `uv run pytest orchestrator/tests/test_console_proposals.py` | 5 passed through the API with the stand-in model: proposals, origin and stated values; fixed, set aside and the person's own edits; the model's proposals grounded or rejected; accept starts a change run with the earlier intent; a design-chat change carries the engine's disposition |
| Console, a 2-bed flat (12 x 9 m footprint assumed by the chat) | 23 plans explored, 27 pruned; footprint 0.5 m shallower or narrower approved (slab margin 23.2 to 27.5, floor area 108 to 102 m², build 24.8 to 24.2 days); entrance moves referred (a stated value); larger footprints rejected. Taking the best path (both reductions) is approved as a whole; accepting it starts a run of 11.5 x 8.5 m that no longer stops on the assumed footprint. No console errors |
| A two-storey test house | 15 proposals and foresight in 3.5 s; with the current intent and stated values, room-side moves approved, footprint and entrance changes referred |

### Limits

- Moves are single edits and their pairs; the engine does not yet swap rooms or reshape the footprint beyond ±0.5 m steps.
- The measures are not weighed against one another: approval needs no measure worse, so most real choices are referred to the person.
- The model proposer has run only with the stand-in model (no credit for a live call).
- Read plans cannot be changed this way (OD-82): change the drawing.

## 11. Stage D8: 3D spatial awareness (2026-12-16, OD-91)

**Pascal Editor's own code, used as it is, and the best of both.** The platform had no model of a plan in three dimensions: no stair a person could climb, no opening in the floor above, no idea which room stands over which. Rather than write one, the platform takes Pascal Editor (github.com/pascalorg/editor, MIT), an open-source 3D building editor, and uses its code: the source is vendored, built from source and called as Pascal calls it.

### Where each side leads

| Question | Who answers | How the other side is held to it |
|---|---|---|
| Where rooms, walls and doors go | The platform's layout (D1 to D7) | Pascal's scene is written from the plan; its findings about the plan are review flags |
| How a stair is shaped, its risers, goings, stride and headroom | Pascal (`planStairPreset` U layout, `planStairSizing`, `measureStair`) | It must fit the stair room; the platform's layout sizes that room for two flights and a landing (`stair_flights`, `stair_landing_depth`) |
| The opening a stair needs in the floor above | Pascal (`syncAutoStairOpenings`, its clearance rule) | The opening must stay inside the stair room (`STAIR_OPENING_PAST_ROOM`) and leave the doors upstairs onto floor: the adapter keeps the side and turn that does |
| Scene consistency and walking routes | Pascal (`verifyScene`, `buildCirculationGraph`) | Compared with the platform's own routes (D2) |
| Clear heights, rooms over rooms, rooms a walk reaches | Both | Compared as agreements (`space.clear_height`, `space.stacks`, `space.reach`); a disagreement stops the run (`SPACE_DISAGREES`) and fails the `space.agree` cross-check |
| A wet room over a habitable or dry room | The platform (`space.json`, illustrative) | Reported beside Pascal's findings, each tagged with its source |

### What was built

| Piece | Files |
|---|---|
| Pascal Editor's core, viewer and nodes source at commit d1b6ab78, with its licence; every change recorded | `pascal/vendor/`, `pascal/vendor/VENDOR.md` |
| Node adapter built from the vendored source (validate, shape stairs, cut openings, stairs, stacks, clear heights, heads under beams, verify, circulation; JSON lines on stdin) and its tests | `pascal/src/service.mjs`, `pascal/src/service.test.mjs`, `pascal/build.mjs` |
| The plan as a Pascal scene (site, building, levels and a roof level, slabs with holes, walls with doors and windows, zones and ceilings, stairs, beams and columns from D2) and the adapter process | `blocks/floorplan/src/edp_floorplan/pascal.py` |
| The spatial model: Pascal's results, the platform's own, the agreements, findings | `blocks/floorplan/src/edp_floorplan/space.py` |
| Block `fp_space` (floor plan and load path in, `spatial_model` out) in both floor-plan pipelines; `space.agree` cross-check | `checks_blocks.py`, `verify.py`, `orchestrator/src/edp_orchestrator/server.py` |
| Contracts: `spatial_model` 0.1.0 (new); `floor_plan` 0.3.0 (additive: `Slab.holes`) | `contracts/src/edp_contracts/artifacts/`, `contracts/schemas/` |
| Layout: stair openings in the slab above; stair rooms sized for two flights and a landing | `layout.py`, `domain_packs/residential/layout.json`, `space.json`, `knowledge.json` |
| Console: React 19; **3D space (Pascal)** drawn by Pascal's viewer and element renderers from the vendored source, with view modes, agreements, stairs, findings and rooms | `console/src/components/SpaceView.tsx`, `console/vite.config.ts`, `console/src/pascal.d.ts` |

No Pascal hosted service, CDN or bundled asset is used: the viewer's asset paths point at the console's own origin and it draws without textures, so a client's plan never leaves the platform. Pascal's bundled models and materials are not MIT and are not copied.

### How it was verified

| Check | Result |
|---|---|
| `npm test` in `pascal/` | 6 passed: the adapter against Pascal's own functions |
| `uv run pytest blocks/floorplan/tests/test_fp_pascal.py` | 3 passed: a two-storey house through Pascal with no scene errors, a U stair of 9 and 8 risers (risers 176.5 mm, goings 280 mm, stride 633 mm, headroom 2.08 m), its opening (6.42 m²) inside the stair room, every room reached; a bathroom over a living room found; the block's agreements all hold |
| Floor-plan validation (`eval/tests/test_eval_floorplan_vv.py`) | 12 of 12 drawings give the same analysis as their labels, after the set was regenerated from the current pack (`python -m edp_eval.synth --out eval/golden/data/floorplans --floorplans 12 --seed 2026`); the old set's stairs had no landing and Pascal could not climb them |
| Console, a two-storey house | The run stops at the 3D step on a bathroom over the kitchen-living room (the platform's check); Pascal and the platform agree on 9 clear heights, 6 rooms over rooms and 10 rooms reached; Pascal's viewer draws both levels, the stair and the roof, stacked or exploded, walls up or cut away; no console errors |

### Limits

- The 3D view is for looking, not editing: editing through Pascal's editor and back into the plan is stage D9 (§12).
- Stairs are U-shaped with two flights; a straight or L stair needs a longer room than the layout gives.
- IFC import and export through Pascal's converter: stage D9 (§12).
- Pascal is upgraded by hand (VENDOR.md); the console bundles its viewer source (about 1.5 MB, loaded only when the view opens).

## 12. Stage D9: editing in 3D, round trip (2026-12-17, OD-92)

**Pascal Editor's own editor, and the platform's engine decides.** D8 let a person look at a plan in three dimensions. D9 lets them change it there, with Pascal's tools, and sends every change back through the same checks as any other: nothing an edit does reaches the plan until the engine of D7 has judged it and the person has accepted it.

### The round trip

1. **Edit in 3D** (above the plan) opens Pascal's editor on the run's scene: the one Pascal prepared and checked in the 3D step (`GET /api/runs/{run}/scene`). Walls, doors, windows, rooms and stairs are moved and resized with Pascal's tools, in 3D or on its 2D plan; its inspector sets sizes and positions by number.
2. **Check the edit** sends the scene as it stands (`POST /api/runs/{run}/scene/check`). The scene is read back into a `floor_plan` (`scene_read.read_scene`) and disposed of as the person's own change (`proposals.dispose_plan`): rejected when it changes nothing (R1), changes a value the person fixed (R2), does not make a valid plan (R3) or fails the cross-checks (R4); referred when it costs a must-requirement, now fails a rule ("now fails: …"), changes what was asked for at the start or breaks an intent; approved otherwise. The verdict shows the changes in words, the gains and costs on every measure, and how far it reaches.
3. **Accept as a change** (`POST /api/runs/{run}/scene/accept`) disposes of it once more and, unless rejected, starts a change run on the floor-plan read pipeline: its input is the edited scene, its parent the run edited. It is checked like any plan (rules, slab, 3D, verification) and against what the earlier plan meant to keep (D4).

### Reading a scene back

| Plan part | From the scene |
|---|---|
| Levels | Level nodes with walls or rooms (a roof's level is a support level, not a storey); elevations added up from the heights |
| Rooms | Zones: name, outline and type (from the scene's metadata, else the base plan, else the room's name by the pack's reading words). Pascal's editor finds rooms again whenever walls change (its space detection) and draws them to the walls' centrelines; an edge on a centreline is moved to the wall's face, so a room is measured as the plan measures it (its clear floor) |
| Walls | Wall nodes; the rooms each bounds worked out again from the outlines; outside walls kept from the base plan, else a wall with a room on one side only |
| Doors and windows | Hosted by their walls, the offset from Pascal's wall-local position; the rooms a door joins found from the outlines |
| Slabs | Slab nodes; the stair openings worked out again from the stair rooms below |
| Footprint | The outside walls' extent |

What it cannot read is flagged for review, not guessed (`SCENE_ROOM_TYPE`, `SCENE_OPENING_UNHOSTED`, `SCENE_OPENING_PAST_WALL`, `SCENE_DOOR_ONE_SIDE`, `SCENE_ROOM_OFF_WALLS`, …). Every element cites its scene node, and the scene its SHA-256.

### IFC

A run's plan goes out as an IFC4 file written by Pascal's exporter from the run's scene (`GET /api/runs/{run}/plan.ifc`; the same plan gives the same file). An IFC file is a new input (Fabric kind `ifc`, beside `pascal_scene`): `fp_read` turns it into a scene with Pascal's converter (on `web-ifc`, in the Node adapter) and reads it as above, room types from the rooms' names.

### What was built

| Piece | Files |
|---|---|
| Pascal's editor and IFC converter source at commit d1b6ab78; every change recorded | `pascal/vendor/editor/`, `pascal/vendor/ifc-converter/`, `pascal/vendor/VENDOR.md` |
| Adapter: `ifc_export`, `ifc_import`, `detect_rooms` (Pascal's space detection) and their tests | `pascal/src/service.mjs`, `pascal/src/service.test.mjs`, `pascal/build.mjs` |
| A scene read back into a plan | `blocks/floorplan/src/edp_floorplan/scene_read.py` |
| An edited plan disposed of as the person's change; `measure` (an assessment of a plan as it stands); `plan_brief` | `blocks/floorplan/src/edp_floorplan/proposals.py` |
| `fp_read` reads Pascal scenes and IFC files; the Fabric detects them | `blocks/floorplan/src/edp_floorplan/block.py`, `platform/fabric/src/edp_fabric/filetype.py` |
| API: scene, check, accept, IFC; stand-in icons for Pascal's panels | `orchestrator/src/edp_orchestrator/server.py` |
| Console: **Edit in 3D**, Pascal's editor in its own page with the engine's verdict beside it; stand-ins for Next.js, Iconify, PDF export and AI geometry scripts; Tailwind v4 for that page only | `console/edit3d.html`, `console/src/edit3d/`, `console/src/components/EditView.tsx`, `console/src/shims/`, `console/src/pascalBoot.ts`, `console/vite.config.ts` |

### How it was verified

| Check | Result |
|---|---|
| `npm test` in `pascal/` | 8 passed: D8's six, the room Pascal finds from four walls, a scene out to IFC and back |
| `uv run pytest blocks/floorplan/tests/test_fp_scene_read.py` | 8 passed: a two-storey house reads back from its scene as the same plan; rooms Pascal redraws read back to the same areas; nothing changed is rejected (R1), a door slid 300 mm approved, the WC drawn smaller with its area fixed rejected (R2), a wall moved so the WC is 0.7 m wide referred with "now fails: wc width"; an added door is listed with the two rooms it joins; types from names; out to IFC and back gives the same rooms, walls and openings |
| `uv run pytest orchestrator/tests/test_console_scene.py` | 2 passed: through the API, a door moved in the scene is approved, accepted with a reviewer and run as a change whose plan has the door 300 mm along; a plan out to IFC and uploaded back reads the same rooms |
| Console, a two-storey house | Pascal's editor opens the run's scene in 3D and on its 2D plan. The scene as loaded is rejected (R1, nothing changed). The WC door widened to 1.00 m in Pascal's inspector is approved ("moves or resizes door L0.D7", better on build time and foundation load, worse on nothing) and accepted: the change run reads the scene (the door 1000 mm wide, every room's area unchanged) and runs to the 3D step. Every request stays on the console's origin |

### Limits

- The reviewer who accepts an edit is fixed until the console has sign-in (as in D7).
- Adding or removing a storey in the editor is read, but the layout's stair rules were written for the storeys it made.
- IFC files from other tools are read as far as Pascal's converter reads them; their room names must match the pack's words, or the rooms are flagged.
- An edit the engine refers is decided by the person accepting it; there is no separate sign-off step.

## 13. Stage D10: freer layouts (2026-12-18, OD-93)

**Pascal's plan geometry, and the platform's layout decides where rooms go.** Until D10 every plan was a rectangle, every room opened off the corridor and every door sat in the middle of its wall (the starting limits of OD-79). D10 lifts the three.

### What a brief can now say

| Field | Meaning | D7 edit |
|---|---|---|
| `footprint_cuts` | Up to two corners left out: `corner` (north-east, north-west, south-east, south-west), `width_m`, `depth_m` | `cut:north-east:=4x2`, `cut:north-east:=none` |
| `rooms[].through` | The room it is entered through (an en-suite through its bedroom), instead of the corridor | `room:En-suite@0.through:=Bedroom 1` |
| `rooms[].door_at` | `middle` or `end` of its wall; `any` leaves it to the pack (`door_at_end_types`: bedroom, study near an end) | `room:Bedroom 2@0.door:=middle` |

The plan gains `outline` (empty for a rectangle); `floor_plan` is 0.4.0. The design chat's prompt (`fp-design-chat-2`) uses the new fields only when the person describes them.

### How the layout uses them

- **Corners.** A corner takes floor from one row, so rows are balanced and the corridor placed counting it; the row beside the corner shares its floor by area, not length. A room the corner cuts into is L-shaped. A partition that would leave an arm narrower than `min_arm_width` (3 m) is put on the corner's face or an arm's width from it, and each free room (with any room entered through it) is tried at the corner's end; the order and positions that keep the rooms nearest their targets, and wide enough for their size, are kept. The room at the corridor's end where the entrance is gets the width for a door clear of the entrance's swing. Outside walls follow the outline; windows are placed again on the walls the corner changed. A corner too deep is refused with the deepest that fits (a 5 m corner on a 10 m deep house: "at most 4.40 m leaves the north rooms there 1.8 m deep").
- **Rooms through rooms.** A room goes just east of its host in the host's row and its door is in the partition between them. Rule `access.through_room` checks that a room not reached from the corridor is entered through a type the pack allows (`rules.json` `through_hosts`: a bathroom or WC through a bedroom, living room or utility; not a WC through the kitchen).
- **Doors.** Each door is placed at the first spot along its wall whose keep-out (Pascal's `doorKeepoutFromWall`: the leaf, its clear depth on the side it swings into, a walkway on the other) is clear of every door placed before it, the entrance first; `DOOR_ZONES_OVERLAP` when none is. Rule `door_clear_zone` checks every door and entrance of a plan, read or made, the same way.

### Everywhere else

| Part | Change |
|---|---|
| Geometry | `plangeom.py`: Pascal's `plan-geometry.ts` and `door-clearance.ts` ported (VENDOR.md); outlines from cells (the read step's walk), rectangles of an L, its widest rectangle, overlap areas, the corners of an outline |
| Rules | Widths by the widest rectangle inside a room; `access.through_room`; `door_clear_zone` |
| Load path and 3D | An L-shaped room's slab load spread over its rectangles; slabs drawn as their rectangles; the outline used for gross area and room sides |
| Reading | DXF: the building's outline traced with the openings shut and kept when not a rectangle; L-shaped rooms traced without the walls' bands. Pascal scenes: the outline from the ground slab (IFC files are read through a scene, but an L-shaped IFC file has not been tested) |
| Proposals (D7) | `cut:`, `.through:`, `.door:` edits; `footprint.shape` as a stated value; a 3D edit that changes the outline listed |
| Console | The slab highlight follows the outline; the plan's totals say "L-shaped" |
| Report | Limits text: rooms through rooms, corners left out, an L-shaped room's slab panel checked as its rectangle |

### How it was verified

| Check | Result |
|---|---|
| `uv run pytest blocks/floorplan/tests/test_fp_free_layout.py` | 17 passed: Pascal's geometry on an L; each of the four corners left out, one and two storeys, with every rule passing, rooms inside the outline and not overlapping, the outside walls round the outline and the slabs on it; the stair kept away from the corner; an L-shaped bedroom as wide as its wider arm; a corner too deep refused with a depth that then lays out; two corners in one place refused; an L-shaped plan out to DXF and back with the same outline, rooms and areas; checked and verified with no cross-check failing and no must-requirement unmet; an L-shaped room's slab load equal to its area; an en-suite entered through its bedroom passing `access.through_room`, a WC through the kitchen failing it; doors near an end for bedrooms, in the middle for a kitchen and when asked; two doors in one place failing `door_clear_zone`; the D7 edits read, applied and disposed of; out to Pascal's scene and back with the same outline |
| `uv run pytest blocks/floorplan/tests contracts/tests` | All passed, D1 to D9 unchanged |

### Limits

- At most two corners, each a rectangle; no angled or curved walls.
- Not yet tried in the console against a running server, nor with the live design chat (no model credit).
- A room is entered through a room reached from the corridor, not through one entered through another.
- An L-shaped room's slab panel is checked as the rectangle round it, which overstates its span; the bending of an L is not modelled.
- Where a corner leaves a row very short, a room may come out larger than asked rather than too narrow; the layout flags any room below its target.

## Pending (all phases)

- PDF and scanned plans through the vision model (needs model credit); walls at an angle, curved walls; dimension cross-checks; real floor-plan drawings (OD-7, OD-82).
- Beams, walls, bending, shear and long-term deflection (OD-81); the rules and loads of a chosen code (OD-80).

- A live design-chat run once the OpenAI account has credit; then a short rehearsal of create, change and accept.
- Phase B checks and phase C reading (above).
- Layout limits left after D10 (OD-93): at most two corners left out, no angled or curved walls, a room entered through another only one step from the corridor.
- A console end-to-end (Playwright) test of the design chat.
