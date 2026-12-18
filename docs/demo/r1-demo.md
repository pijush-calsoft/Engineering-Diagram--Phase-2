# Release 1 demo script (deck slide 85, Demo 4)

What it shows: a drawing becomes an editable model, a simulation gives a margin, a surrogate maps the margin over the plate thickness and finds the minimum passing thickness, a person changes a value and the model, simulation and report follow, and an engineer signs off a fact-checked report with its audit trail. An optional fourth act reads a floor-plan drawing through its own checks and report. About 15 minutes, all in the console; Act 2 runs in about 3 minutes of machine time plus talk (rehearsed 2026-12-04, §4). §5 maps each step to the deck.

Everything here runs on synthetic drawings and an **illustrative** load (OD-56). Say so at the start.

## 1. Before the demo

| Step | Command or check |
|---|---|
| Tools installed | Python workspace, CalculiX and Gmsh, Node.js ([setup guide](../setup/local-environment.md) §3, §3a, §3b) |
| Console built | `cd console && npm ci && npm run build` |
| Construction drawings | `uv run python -m edp_eval.synth --construction 24 --seed 2026 --out eval/golden/data/construction --uri-prefix s3://edp-fabric/golden/construction` (gives the same 24 drawings as the rehearsal) |
| Optional: floor-plan drawings (Act 4) | `uv run python -m edp_eval.synth --floorplans 12 --seed 2026 --out eval/golden/data/floorplans --uri-prefix s3://edp-fabric/golden/floorplans` |
| Optional: model key | Ask about it and the floor-plan design chat need `OPENAI_API_KEY` in `.env` with account credit (`uv run python -m edp_gateway check`). Without it, both say so and the rest of the demo is unchanged |
| Optional: an unreadable drawing | A DXF whose lettering and dimensions are outlines, e.g. a plan exported from BIMCraft 0.12 (OD-62). Any DXF with no DIMENSION entity does the same |
| Start the console | `uv run python -m edp_orchestrator.server --data-dir var/demo --golden eval/golden/data/construction --port 8765`, then open http://localhost:8765 |
| Check run | Run `con-iso-base_plate-006.dxf` once before the audience arrives, to check CalculiX and Gmsh are found on this machine. Block 7 runs up to 8 CalculiX solves at once; close other heavy work on the machine |
| Keep the clone out of temp folders | Clone and run from a lasting folder. A clone under the Windows temp folder was deleted by a temp cleanup, with its virtual environment and demo runs |

Runs are kept in the data folder (`console_runs.jsonl` and the checkpoints), so a server restart does not lose them and a run waiting for review can still be signed off. For a clean list, start with a new `--data-dir`. If a run is left `stopped` (a server restart in the middle of a block), the masthead **Review queue** lists it with **Resume** ([runbook](../runbooks/console.md)).

The console runs **one run at a time**. A run started while another is working waits for it.

## 2. Script

### Act 1: a plate that passes (about a minute; not timed with block 7 in the console)

1. Untick **Confirm readings first** (Act 2 shows that stop), pick `con-iso-base_plate-006.dxf` (260 × 250 × 25 mm, S275JR) and click **Run sample**.
2. While it runs: the pipeline strip shows each block; **Read from the drawing** shows the dimensions and holes, each traced to the drawing.
3. **Design check** opens on its own: length, width and thickness marked "from drawing", margin **7.8** (34 MPa against 265 MPa).
4. Switch to **Generated model**: the plate block 5 built, with the peak stress marked.
5. Block 7 may stop for review on this plate: with the current settings its surrogate error on 006 was measured at 8.5 %, above the 5 % target (`SURROGATE_ERROR_ABOVE_TARGET`; OD-65). Say what the stop means ("the platform shows when its own shortcut is not accurate enough") and approve it.
6. The run stops at block 8 for sign-off: "the report is a draft until an engineer signs it off".

### Act 2: a plate that fails, changed until it passes (about 5 min)

1. Pick `con-iso-base_plate-003.dxf` (580 × 290 × 15 mm, S355JR). Leave **Confirm readings first** ticked in the masthead (it is on by default and kept per browser) and click **Run sample**.
2. The run stops after block 2 with **Confirm what was read** (deck SD-2): 15 readings (four holes' diameter and position, and the plate's length, width and thickness), each with how it was read and its read confidence, and a chart of the lowest confidence per feature. On this plate every reading is matched to a dimension, so all show 100 %. Click a reading and it lights up on the drawing. To show a correction, set hole1's diameter to 32 and **Apply 1 correction and build the model**: the model script then carries hole1_diameter 32 mm, the drawing is unchanged, the original and the reviewed design graph are both kept, and the report names the reading, both values and the reviewer. Under **Features**, each feature can also be removed ("not a feature") or changed to a slot or a hole, and **Add a missed feature** lets you pick its circle or arcs on the drawing; the values fill in from what you picked. On 003, change hole3 to a 60 x 24 slot, remove hole4 and add a hole on circle 11A: the script then has holes 1, 2 and 5 and a centred slot, and the report lists each change with the reviewer. Otherwise click **Confirm the readings and build the model** (an upload, which builds nothing, shows **Confirm the readings**). Untick the box to run without this stop, as in Act 1.
3. Margin **0.36** in red: 986 MPa against 355 MPa. Block 6 stops for review: the platform does not hide a failing result.
4. Approve the stop in the Design check panel (type a role first). Block 7 now runs its DoE: 9 CalculiX solves over thicknesses from 12 to 30 mm plus 3 spot checks. It adds about 80 s on this plate (§4). Talk through the script view while it runs: **Script** shows block 4's CadQuery script read-only; click a parameter and its dimension lights up on the drawing.
5. **Failure envelope** in the Design check: predicted margin against thickness with its band, the line at margin 1.0, the solver runs by role (training, hold-out, spot check), and the **minimum passing thickness**, where the predicted margin crosses 1.0: about **25.2 mm** on this plate (band 24.5 to 26 mm on 2026-12-04). Beside it: the hold-out error against the 5 % target (3.7 %), the interval coverage with its count (6 of 6; six points are not a calibration claim), Sobol sensitivities (thickness 0.63, load 0.30: "thickness drives most of the margin", the deck's diagnostic level), and the illustrative-load label.
6. Block 7 stops for review when its hold-out error is above 5 %, a spot check falls outside the band, or a DoE or spot-check solve failed twice (`DOE_POINT_FAILED`; a CalculiX run once failed while eight ran at once). On 2026-12-04 the error was 3.7 % and it did not stop; if it does stop, explain it and approve. The report is written (48 of 48 figures traced); its summary says "a margin of 0.36 (below one)" and adds one sentence for the boundary.
7. In **Try another thickness**, type 30 and click **Run again**. The whole run takes about 1 minute at 30 mm (§4). A correction made in step 2 is kept: the new run does not stop to confirm the readings again, and block 2 notes the corrected reading (`READING_CORRECTED`).
8. The new run: thickness marked "changed", a banner says the drawing is unchanged, margin **1.34** (258 MPa against 345 MPa) and "Was 0.36 at 15 mm". The allowable drops because S355 has a lower yield strength above 16 mm (EN 10025-2). No stop at block 6. The envelope from this run puts the boundary at about 25.6 mm (hold-out error 4.0 %), the same answer from the other side; it flags `ENVELOPE_RANGE_CLIPPED` because its range starts at 25 mm.
9. Open the report: the fact-check count ("N of N figures traced", now including the envelope figures), the inputs say "thickness set to 30 mm for this run, where the drawing says 15 mm", and the flags say the drawing must be revised before issue. Download the **PDF** (or the DOCX). Without a model key the text comes from the templates, and the console says so quietly.
10. **Audit trail** tab: every output item of the run with its block, version, source and reviewer; filter "on the drawing only", click a record and its source lights up on the drawing. `lineage.jsonl` and `openlineage.json` download from here.
11. Type a role (e.g. "structural engineer") and click **Sign off**. The role field starts empty at each stop, so the role typed at the margin stop is not carried into the sign-off (a signed copy is locked). The run is completed and the signed copy's hashes check intact (`/api/runs/{id}/signed/verify`). The first run and its report are kept in the runs list; the masthead **Review queue** shows anything still waiting.

### Act 3, optional: a drawing it cannot read (about 10 s)

1. **Upload a file**: the BIMCraft plan (or any DXF with no dimension entity).
2. Block 1 stops with `NO_DIMENSIONS`: the lettering and dimensions are outlines, so nothing can be traced. The platform says so instead of guessing.
3. The upload is marked "client data": uploads are treated as client data by default (OD-39).

### Act 4, optional: a floor plan read, checked and reported (about 3 min)

Floor plans are not in the deck (OD-79). Show them as a second domain pack on the same core: the same review stops, fact check, sign-off and audit trail as the plate.

1. **Upload a floor plan**: `eval/golden/data/floorplans/fp-b-001.dxf` (or any floor-plan DXF). About 5 s to the first stop.
2. **Read the plan** stops for review with `HEIGHTS_ASSUMED`: 23 walls, 15 openings, 8 rooms, 100 m² gross, 84.4 m² net, read from the drawing. The plan sheet and **3D model** show what was read. **Components** shows the plan as a building graph: 1 level, 8 rooms, 23 walls (38 solid parts), 15 openings and 2 slabs, with 169 links. Click a wall: it is outlined with the rooms it bounds and the openings it hosts, and its card lists what it meets (corner or tee) and the slab it carries; every name in the card selects that part. **Loads** shows the load path: 1327 kN from walls, floor and roof reaches 23 strip foundations in balance, and a wall's card says what it carries and where the load goes. **Routes** lists the walk from the entrance to each room; pick one to see it on the plan. **Build** gives the order it goes up in (87 tasks, about 23 days at placeholder rates): drag the day slider and the plan shows what stands on that day; the critical path and the design phases sit under the stages. **Intent** lists what the plan is meant to keep (from the pack's rules and the plan as it stands; a designed plan adds the brief), each checked; a design-chat change is checked against them and stops if it breaks one. **Rules** shows the pack's rule base: each rule's value, reason and the parts it applies to, and the relations between the pack's files (all holding). Approve.
3. **Room and layout rules**: 39 pass, 1 fails, "Bathroom: 1.20 m wide, below the 1.5 m minimum", traced to the room's label on the drawing; click the rule and the bathroom is outlined on the plan. The rules are illustrative, not a building code (OD-80). Approve.
4. **Slab check**: 8 panels, one per room, in CalculiX (about 10 s); smallest margin about 25 under the illustrative loads (OD-81).
   **3D space** (OD-91): the plan checked in three dimensions by Pascal Editor's own code, vendored. **3D space (Pascal)** above the plan draws it in Pascal's viewer; switch levels to exploded and walls to cut away. Beside it, Pascal and the platform agree on 8 clear heights and 8 rooms reached. On a two-storey plan it also shows the U stair Pascal shaped (risers, goings, headroom, the opening in the floor above) and flags a bathroom over a living room.
5. **Verification** (OD-89): the Plan tab lists the pack's 13 requirements. 10 are met, 1 is not: FP-1, room sizes, because of the bathroom's width. Of the other two, one is left to the validation suite and one applies only to changes. All 11 cross-checks between the run's results agree. Open a requirement to see its evidence and the tests behind it.
6. **Floor-plan report**: 51 of 51 figures traced; PDF and DOCX; sign off as in Act 2.
7. With a model key and credit, **Design a floor plan** creates a plan from a brief and edits it by chat, each change a new run. Without one, do not show it.
8. On a designed plan, the Design chat tab lists **Proposals** (OD-90): the engine's own, the model's and your own, each laid out and checked on the whole design and approved, referred or rejected by a published policy. Show a footprint reduction approved, an entrance move referred because it changes what was asked for at the start, and a path two edits deep; take it and accept: a new run starts as a change and is checked like any other.
9. On a run that reached the 3D step, **Edit in 3D** (OD-92) opens Pascal's editor on the plan. On its 2D plan select a door, widen it in the inspector and **Check the edit**: the engine approves it, with what it gains. Accept: a new run reads the edited scene and checks it like any plan. **Download IFC** gives the plan as an IFC4 file another building tool can open.
10. In **Proposals**, type your own edit `cut:north-east:=4x2` (OD-93): the engine lays out the house with that corner left out and says what it gains and costs. Accept it: the plan is L-shaped, the rooms by the corner share its floor, and every door opens clear of the others. `room:<name>@0.through:=<bedroom>` enters a room through another.

## 3. Questions to expect

| Question | Answer today |
|---|---|
| Where does the 100 kN come from? | It is illustrative and labelled so on screen and in the report; real load cases need the structural owner (OD-56) |
| Is the mesh fine enough? | The peak stress sits where the plate is clamped at a bolt hole, and there it keeps growing as the mesh is refined: on this plate the margin is 0.42, 0.36 and 0.34 on three meshes, and at 30 mm 1.34 on block 6's mesh but 1.16 on the finest. Displacement converges within about 1 %. So the 0.36 is a property of the mesh; how to report it is open with the structural engineer (OD-57), and the lasting fix is a bolt and washer model (OD-56) |
| How accurate is the surrogate? | The target is a hold-out error of at most 5 % (AC-P5-02). Measured: 3.7 % at 15 mm and 4.1 % at 30 mm on this plate, 8.5 % on plate 006, which is why block 7 can stop for review. On the first build the 90 % band covered 6 of 6 check points per run; coverage was not recorded for the current meshing, so quote the count the console shows. Six points cannot show the band is calibrated, so we do not claim it (TBD-AC-5). Settings are starting values (OD-65) |
| Why a Gaussian process and not a PINN? | The plan names the Gaussian-process family; the deck prefers PINN or reduced-order models. That choice is open (OD-16) |
| Who may change a value? Does the drawing get updated? | Open (OD-63). Today any console user can change the thickness; the change is recorded and the report says the drawing must be revised |
| Can it change other values? | Thickness only for now (OD-63); block 7 also varies thickness only |
| Are these real drawings? | No, synthetic drawings from our generator (OD-7) |
| Who wrote the report text? | Templates, with every number put in by code and checked against the results before release. A language-model rewrite and an LLM judge are built but have run only against a test model, not a live one (OD-66) |
| Can I trace a number back? | Yes: the audit trail lists every output item with its source on the drawing, block, version and reviewer, and exports OpenLineage events (not sent anywhere in the POC; OD-70) |
| The deck shows a seat recliner bracket. Why a base plate? | The team works on construction drawings, so the first domain pack is construction (and residential for floor plans). The deck's domain packs (slide 34) are configuration on one core; a seat pack is pending its drawings and load cases |
| The deck has a Java Controller, Kafka and an mTLS gateway. Where are they? | This build follows the repo's plan: a Python orchestrator, a React console and an in-process gateway (OD-9, OD-10). There is no login or role check yet; sign-off takes a typed role |
| Where is the model benchmark report (deck Demo 4)? | Not built. Block 4 writes the CadQuery script from a template; benchmarking text-to-CAD models (F-22) is not started |
| Is generated code safe to run? | Today the code comes from templates. Block 5 checks each script before running it, runs it with a minimal environment and a time limit on everything it starts, and measures the result in a separate process. Without an OS sandbox a script that passed the check could still reach files and the network, so LLM-written code needs a decision first (OD-67) |

## 4. Rehearsal record

All timings are from the development laptop (Windows 11, 14 cores). They were shared with other CalculiX runs during the 2026-11-27 measurements, so those are indicative.

| Date | Machine | Result |
|---|---|---|
| 2026-11-26 | Development laptop, Windows 11 | 006: under 30 s, margin 7.8. 003: 66 s to the block 6 stop, margin 0.36; report 2 s after approval. Re-run at 30 mm: 30 s, margin 1.34, 22 of 22 figures traced. BIMCraft plan: 4 s, stops at block 1 with `NO_DIMENSIONS`. Server restarted mid-rehearsal: all four runs listed again and the 30 mm run signed off. Block 7 was a stub |
| 2026-11-27 | Development laptop, shared | Not rehearsed end to end with the final code. Measured pieces: console check run of 003 with the first block 7 build: block 6 stop (0.36) and block 7 stop (hold-out error 6.3 %) approved, boundary 25.2 mm (24.1 to 26.7), no sideways scroll at 1440 or 375 px. Block 7 on 003 through the orchestrator (first build): 79.5 s at 15 mm (whole pipeline to the report stop 136 s), 35.3 s at 30 mm (pipeline 47 s). Block 7 with the current mesh check (scratch script, not the console): 122 s and 3.7 % at 15 mm, 66 s and 4.1 % at 30 mm, 28 s and 8.5 % on 006. Restart drill: server killed during block 6 on 003, resumed, reached the sign-off stop with margin 0.36 and a PDF, 151 s from the kill. Rehearse once more before the demo and replace these figures |
| 2026-12-04 | Development laptop, fresh clone at `1464ec9`, new data folder | Act 2 end to end in the console. 003: 45 s to the block 6 stop, margin 0.36. After approval block 7 took 78 s: boundary 25.2 mm (24.5 to 26), hold-out error 3.7 %, 6 of 6 inside the band, no block 7 stop; report 48 of 48 traced. Re-run at 30 mm: 58 s to the sign-off stop, margin 1.34, boundary 25.6 mm, error 4.0 %, 46 of 46 traced. Signed off; signed copy verified intact (11 hashes); 130 lineage records. Act 4 through the API: `fp-b-001.dxf` read in 5 s (8 rooms), rules 39 pass and 1 fail, slab check 10 s, report 51 of 51 traced. Not run: Act 1, Act 3 (no BIMCraft plan on hand), Ask about it and the design chat (no model key) |

## 5. How the demo maps to the deck

The deck's Release 1 demo (slide 85, Demo 4) is "drawing to editable model, simulation evidence, margin and insight report; benchmark report; test results; handover". This table says what the console shows for each part, so the presenter can name the slide and be clear about what is not built.

| Deck | What the demo shows | Not shown |
|---|---|---|
| Pipeline, eight steps (slide 30) | The pipeline strip: parser, interpretation, knowledge graph, generation, OpenCAD adapters, solver connectors, surrogate, insight report | |
| SD-1 Upload and read (slide 69) | Upload, drawing viewer, every value traced to its entity, pipeline as the step tree | Chat intake of the drawing with a brief; the floor-plan design chat needs a model key |
| SD-2 Review the interpreted design (slide 70) | Confirm what was read (Act 2 step 2): each reading with its source and read confidence, lowest confidence per feature, corrections kept with the reviewer and carried into re-runs; review stops when a block flags something | Features beyond holes and one centred slot; a slot placed anywhere but the plate's centre |
| SD-3 Generate the model (slide 71) | Editable CadQuery script with parameters linked to the drawing; STEP and STL; model view | Candidate models ranked on a benchmark (F-22); OpenSCAD candidate |
| SD-4 Simulate and map the envelope (slide 72) | CalculiX margin; DoE; surrogate with hold-out error against the 5 % gate and spot checks; minimum passing thickness | Monte Carlo; several parameters at once (thickness only, OD-63); PINN or ROM (a Gaussian process, OD-16) |
| SD-6 Insight levels (slide 75) | Descriptive (margin) and diagnostic (Sobol split), the two Release 1 levels; the boundary is a first "next design move" (slide 51) | Predictive and prescriptive (Release 2) |
| SD-7 Recommended changes (slide 76) | "Try another thickness": a new run with the change marked and "drawing must be revised" | Redlines and write-back (Release 2) |
| SD-8 Report studio (slide 77) | N of N figures traced, PDF and DOCX, sign-off that locks a hashed copy, audit trail with sources on the drawing | Audience switch; PPTX (Release 2) |
| Model Gateway (slide 45) | Model calls logged in the masthead | Certificate and token access |
| Roles and login (F-02, F-29) | | No login; sign-off takes a typed role |
| Domain packs (slide 34) | Construction (plate) and residential (floor plans, Act 4) on one core | Seat pack |
| Test results and handover | Local CI: `bash scripts/ci/run_ci.sh` | Benchmark report |
