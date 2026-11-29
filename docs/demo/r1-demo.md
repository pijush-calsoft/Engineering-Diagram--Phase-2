# Release 1 demo script (deck slide 85, Demo 4)

What it shows: a drawing becomes an editable model, a simulation gives a margin, a surrogate maps the margin over the plate thickness and finds the minimum passing thickness, a person changes a value and the model, simulation and report follow, and an engineer signs off a fact-checked report with its audit trail. About 15 minutes (not yet timed with block 7), all in the console.

Everything here runs on synthetic drawings and an **illustrative** load (OD-56). Say so at the start.

## 1. Before the demo

| Step | Command or check |
|---|---|
| Tools installed | Python workspace, CalculiX and Gmsh, Node.js ([setup guide](../setup/local-environment.md) §3, §3a, §3b) |
| Console built | `cd console && npm ci && npm run build` |
| Construction drawings | `uv run python -m edp_eval.synth --construction 24 --seed 2026 --out eval/golden/data/construction --uri-prefix s3://edp-fabric/golden/construction` (gives the same 24 drawings as the rehearsal) |
| Optional: an unreadable drawing | A DXF whose lettering and dimensions are outlines, e.g. a plan exported from BIMCraft 0.12 (OD-62). Any DXF with no DIMENSION entity does the same |
| Start the console | `uv run python -m edp_orchestrator.server --data-dir var/demo --golden eval/golden/data/construction --port 8765`, then open http://localhost:8765 |
| Check run | Run `con-iso-base_plate-006.dxf` once before the audience arrives, to check CalculiX and Gmsh are found on this machine. Block 7 runs up to 8 CalculiX solves at once; close other heavy work on the machine |

Runs are kept in the data folder (`console_runs.jsonl` and the checkpoints), so a server restart does not lose them and a run waiting for review can still be signed off. For a clean list, start with a new `--data-dir`. If a run is left `stopped` (a server restart in the middle of a block), the masthead **Review queue** lists it with **Resume** ([runbook](../runbooks/console.md)).

The console runs **one run at a time**. A run started while another is working waits for it.

## 2. Script

### Act 1: a plate that passes (about a minute; not timed with block 7 in the console)

1. Pick `con-iso-base_plate-006.dxf` (260 × 250 × 25 mm, S275JR) and click **Run sample**.
2. While it runs: the pipeline strip shows each block; **Read from the drawing** shows the dimensions and holes, each traced to the drawing.
3. **Design check** opens on its own: length, width and thickness marked "from drawing", margin **7.8** (34 MPa against 265 MPa).
4. Switch to **Generated model**: the plate block 5 built, with the peak stress marked.
5. Block 7 may stop for review on this plate: with the current settings its surrogate error on 006 was measured at 8.5 %, above the 5 % target (`SURROGATE_ERROR_ABOVE_TARGET`; OD-65). Say what the stop means ("the platform shows when its own shortcut is not accurate enough") and approve it.
6. The run stops at block 8 for sign-off: "the report is a draft until an engineer signs it off".

### Act 2: a plate that fails, changed until it passes (about 5 min)

1. Pick `con-iso-base_plate-003.dxf` (580 × 290 × 15 mm, S355JR) and click **Run sample**. About 1 minute to the first stop.
2. Margin **0.36** in red: 986 MPa against 355 MPa. Block 6 stops for review: the platform does not hide a failing result.
3. Approve the stop in the Design check panel. Block 7 now runs its DoE: 9 CalculiX solves over thicknesses from 12 to 30 mm plus spot checks. It adds about 80 to 120 s on this plate (§4). Talk through the script view while it runs: **Script** shows block 4's CadQuery script read-only; click a parameter and its dimension lights up on the drawing.
4. **Failure envelope** in the Design check: predicted margin against thickness with its band, the line at margin 1.0, the solver runs by role (training, hold-out, spot check), and the **minimum passing thickness**, where the predicted margin crosses 1.0: about **25.2 mm** on this plate (band 24.1 to 26.7 mm in the console check run). Beside it: the hold-out error against the 5 % target, the interval coverage with its count (read the count from the console: 6 of 6 was measured on the first build only, before the current meshing; not a calibration claim), Sobol sensitivities, and the illustrative-load label.
5. Block 7 stops for review when its hold-out error is above 5 %, a spot check falls outside the band, or a DoE or spot-check solve failed twice (`DOE_POINT_FAILED`; a CalculiX run once failed while eight ran at once). In the console check run it stopped at 6.3 %; with the current mesh check the error measured 3.7 % (§4), so expect no stop, but if it does stop, explain it and approve. The report is written; its summary says "a margin of 0.36 (below one)" and adds one sentence for the boundary.
6. In **Try another thickness**, type 30 and click **Run again**. Block 7 adds about 35 to 66 s at 30 mm (§4).
7. The new run: thickness marked "changed", a banner says the drawing is unchanged, margin **1.34** (258 MPa against 345 MPa) and "Was 0.36 at 15 mm". The allowable drops because S355 has a lower yield strength above 16 mm (EN 10025-2). No stop at block 6. The envelope from this run puts the boundary at about 25.6 to 25.7 mm, the same answer from the other side.
8. Open the report: the fact-check count ("N of N figures traced", now including the envelope figures), the inputs say "thickness set to 30 mm for this run, where the drawing says 15 mm", and the flags say the drawing must be revised before issue. Download the **PDF** (or the DOCX). Without a model key the text comes from the templates, and the console says so quietly.
9. **Audit trail** tab: every output item of the run with its block, version, source and reviewer; filter "on the drawing only", click a record and its source lights up on the drawing. `lineage.jsonl` and `openlineage.json` download from here.
10. Type a role (e.g. "design lead") and click **Sign off**. The run is completed. The first run and its report are kept in the runs list; the masthead **Review queue** shows anything still waiting.

### Act 3, optional: a drawing it cannot read (about 10 s)

1. **Upload a file**: the BIMCraft plan (or any DXF with no dimension entity).
2. Block 1 stops with `NO_DIMENSIONS`: the lettering and dimensions are outlines, so nothing can be traced. The platform says so instead of guessing.
3. The upload is marked "client data": uploads are treated as client data by default (OD-39).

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
| Is generated code safe to run? | Today the code comes from templates. Block 5 checks each script before running it, runs it with a minimal environment and a time limit on everything it starts, and measures the result in a separate process. Without an OS sandbox a script that passed the check could still reach files and the network, so LLM-written code needs a decision first (OD-67) |

## 4. Rehearsal record

All timings are from the development laptop (Windows 11, 14 cores), shared with other CalculiX runs during the 2026-11-27 measurements, so they are indicative.

| Date | Machine | Result |
|---|---|---|
| 2026-11-26 | Development laptop, Windows 11 | 006: under 30 s, margin 7.8. 003: 66 s to the block 6 stop, margin 0.36; report 2 s after approval. Re-run at 30 mm: 30 s, margin 1.34, 22 of 22 figures traced. BIMCraft plan: 4 s, stops at block 1 with `NO_DIMENSIONS`. Server restarted mid-rehearsal: all four runs listed again and the 30 mm run signed off. Block 7 was a stub |
| 2026-11-27 | Development laptop, shared | Not rehearsed end to end with the final code. Measured pieces: console check run of 003 with the first block 7 build: block 6 stop (0.36) and block 7 stop (hold-out error 6.3 %) approved, boundary 25.2 mm (24.1 to 26.7), no sideways scroll at 1440 or 375 px. Block 7 on 003 through the orchestrator (first build): 79.5 s at 15 mm (whole pipeline to the report stop 136 s), 35.3 s at 30 mm (pipeline 47 s). Block 7 with the current mesh check (scratch script, not the console): 122 s and 3.7 % at 15 mm, 66 s and 4.1 % at 30 mm, 28 s and 8.5 % on 006. Restart drill: server killed during block 6 on 003, resumed, reached the sign-off stop with margin 0.36 and a PDF, 151 s from the kill. Rehearse once more before the demo and replace these figures |
