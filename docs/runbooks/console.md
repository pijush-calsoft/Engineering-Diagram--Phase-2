# Runbook: the local console

**Status: written and drilled 2026-11-27** (plan Phase 6 "Hardening": runbooks, backup and restore drill, chaos test; acceptance-criteria.md AC-P6-08). For the engineer or operator who runs the console on their own machine. Setup of the tools themselves: [docs/setup/local-environment.md](../setup/local-environment.md). Security findings: [docs/security/r1-security-review.md](../security/r1-security-review.md).

The console is one process, `edp_orchestrator.server`, that serves the UI and the API and runs the blocks. Everything a run leaves behind is in its **data folder** (`--data-dir`):

| In the data folder | What it is |
|---|---|
| `checkpoints.sqlite` | Run state (LangGraph checkpoints): which blocks finished, review decisions |
| `catalogue.sqlite` | Data Catalogue: every artifact, its block, version and source locators |
| `knowledge_graph.sqlite` | Block 3's similar-part index |
| `gateway/usage.sqlite` | Model calls and their cost (only when a model key is set) |
| `console_runs.jsonl` | The console's run list: upload, data class, parameters, parent run |
| `fabric/` | Data Fabric: uploads (raw zone) and block outputs (cleaned zone) |

The console runs **one pipeline at a time** (`Console.lock`). Further run requests are accepted and wait their turn. Load test, stub blocks of 0.02 s each: 20 concurrent requests were all accepted within 0.4 to 3.0 s and all 20 runs completed in 6.1 to 10.8 s (three runs); 50 concurrent requests were accepted within 8.2 to 8.5 s and completed in 21.2 to 21.8 s (three runs); nothing was lost after the fix in finding 12 of the security review (orchestrator/tests/test_platform_load.py; the concurrency level is a starting value, TBD-AC-11, OD-67).

## Start

```
uv run python -m edp_orchestrator.server --data-dir var/console --golden eval/golden/data/synthetic eval/golden/data/construction
# open http://127.0.0.1:8765
```

- Build the UI first if `console/dist` is missing (`console/README.md`).
- The server binds 127.0.0.1 by default and then refuses requests from other sites, other local web servers (only the console's own port and the Vite dev port 5173 may post) and re-bound host names. Requests without an Origin (curl) pass. Do not start it with `--host 0.0.0.0` or another address while the data folder holds client data: the API has no sign-in and anyone who reaches the port sees and changes every run.
- Startup takes about 20 s on the development machine (block imports).

## Stop and restart

- Stop with Ctrl+C in the server's terminal. A run that was in progress is left **stopped** at the block it was in; finished blocks are kept.
- Start again with the **same** `--data-dir`. The runs list comes back from `console_runs.jsonl` and the checkpoints; an interrupted run shows the state `stopped`.
- A solver started by block 6 is a separate process and may keep running after the server is killed (Windows does not end child processes with their parent). Check with `tasklist | findstr /i "ccx gmsh"`; end a leftover process with `taskkill /PID <pid> /F` if no other console is using it.

## Resume a stopped run

A run is `stopped` when a block failed or the server stopped during a block. It is different from `awaiting_review` (a person must approve or reject in the console).

1. Find it: the masthead **Review queue** in the console lists runs waiting for review and runs that stopped mid-block. Or `GET http://127.0.0.1:8765/api/runs` lists every run with its `state`. The run's page shows the block that is next.
2. Fix the cause if a block failed (the flag on the failed block says why; see the solver and model sections below).
3. Resume it: click **Resume** in the Review queue, or under the pipeline strip of the open run. From a shell:

   ```
   curl.exe -X POST http://127.0.0.1:8765/api/runs/<run-id>/resume
   ```

   Answers: 200 resumed; 404 unknown run; 409 the run is not stopped (completed, waiting for review, rejected, or running now). The failed block runs again; the blocks before it do not.

Drilled 2026-11-27 on the real pipeline: the server was killed while block 6 ran CalculiX on `con-iso-base_plate-003.dxf`; after a restart the run showed `stopped` with blocks 1 to 5 kept and block 6 next; `resume` re-ran block 6 once, the run stopped for the block 6 and block 7 reviews, and after both approvals it reached the block 8 sign-off stop with margin 0.36 and a 84,649-byte PDF report (151 s from the kill to the end). The stub-block version runs in CI: `orchestrator/tests/test_platform_chaos.py`.

## Review queue and audit trail

- **Review queue** (masthead button, with the number of runs waiting; `GET /api/review-queue`): every run waiting for a reviewer, with the flags of the block that stopped, and every run that stopped mid-block, with **Resume**. A click opens the run. Approve or reject in the run's Design check (block 6, block 7 and the block 8 sign-off). A decision applies only to the stop the reviewer saw; a second approval sent for the same stop is refused, so it cannot sign off the next one.
- **Audit trail** (tab beside "Ask about it"; `GET /api/runs/{id}/lineage`): the run's element-level lineage, one row per output item with block, version, source level, reviewer and model used. Filter it, click a row to highlight its source on the drawing, and download `lineage.jsonl` or `openlineage.json` (`GET /api/runs/{id}/lineage.jsonl`, `/openlineage.json`) to keep with the report. The OpenLineage events are written for export only; nothing is sent to a lineage server in the POC.

## Signed report copies

Deck slide 77 ("Signed copies are locked"); OD-61, OD-77. Code: `orchestrator/src/edp_orchestrator/signoff.py`, `blocks/b8_report/src/edp_b8_report/signed.py`.

- **Sign off.** In the run's Design check, type the reviewer (a role, such as `design-lead`; no personal names) and click **Sign off** at the block 8 stop. Approving writes the signed DOCX and PDF once: the same report as the draft, with the draft line replaced by "Signed off by *reviewer* on *date (UTC)*. Locked copy: its SHA-256 hashes are recorded in the run's sign-off manifest." This wording is a **placeholder pending OD-40**. The draft DOCX and PDF stay as they were (`/report.docx`, `/report.pdf`).
- **What is kept.** A manifest (`b8_report.signed.manifest.json` in the run's Fabric dataset) with the SHA-256 of the report JSON, the signed DOCX and PDF, the draft DOCX and PDF the reviewer saw, every input block 8 read (stub or skipped inputs are listed without a hash) and the domain-pack file hashes, plus the reviewer text, the time (UTC) and the run id. The three files are registered in the Data Catalogue under block 8 (kinds `signed_docx`, `signed_pdf`, `signed_manifest`) and appear in the audit trail with the approval. The manifest's own SHA-256 is also kept in the run's checkpoint, in the review entry.
- **Locked.** A run is signed once. A second approval answers 409; a new run is never started under a run id that has a signed copy (the check also reads the Fabric, so a lost Catalogue does not unlock it). To change anything, use **Try another thickness** or run the drawing again: that is a new run with its own report.
- **Reject** writes nothing signed. If the sign-off cannot be written (an empty reviewer answers 422; a run made before this change kept no document metadata and must be run again), no decision is recorded and the run stays at the sign-off stop; the server log says why.
- **Endpoints** (all 404 before sign-off):

  | Endpoint | Returns |
  |---|---|
  | `GET /api/runs/{id}/signed` | the manifest, its Fabric URI and its SHA-256 |
  | `GET /api/runs/{id}/signed/verify` | every hash recomputed from the stored bytes: `intact`, one check per file, and `problems` naming each changed or missing file |
  | `GET /api/runs/{id}/signed.pdf`, `/signed.docx` | the signed copy, served only while it matches its manifest (409 when it was changed) |

- **Console.** Once signed, the Report section shows "Signed copy (locked)", the manifest hash (first 16 hex digits; the full hash on hover), whether all hashes still match, and the signed PDF and DOCX downloads. A changed copy shows what changed and offers no download.
- **If verify reports a change.** Do not re-sign. Restore the data folder from the last backup (see below) into a new folder, check `signed/verify` there, and keep the changed folder for investigation.

Not decided (OD-77): whether signed copies must be PDF/A, who may sign (today anyone who can reach the local console), and moving signed copies to the Fabric's `final` zone with branch protection once lakeFS replaces the local adapter.

## Floor plans

**Design a floor plan** in the masthead opens the design chat (OD-79; [ADR-0014](../adr/0014-floor-plans-and-design-chat.md)).

- **Describing a plan:** describe the rooms, rough sizes, sides and storeys. The model writes a brief through the Model Gateway, and the layout checks it before anything runs. A brief that fits starts a floor-plan run (block `fp_design`): the plan sheet (one level at a time), a 3D model, and the **Plan** tab with the room schedule and totals.
- **Review stop:** the run stops for review when the brief carries assumptions the chat made, or the layout changed something. **Accept design** records the reviewer like any review.
- **Checks and report:** after the design is accepted, the run checks the illustrative room and layout rules (`fp_checks`, OD-80), each slab panel in CalculiX (`fp_structure`, OD-81; about 2 s per panel), and writes a fact-checked report that stops for sign-off (`fp_report`). A failed rule or a slab past its limit stops the run first. **Sign off** in the Plan tab writes the locked signed copy, as for base plates (see Signed report copies).
- **Reading a floor-plan drawing:** **Upload a floor plan** (a DXF) reads it into a plan (`fp_read`, OD-82), then runs the same checks and report. The run first stops for a person to review the reading: heights are not on a plan and come from the pack. A drawing with no recognised wall layer fails and names its layers: add the layer to `domain_packs/residential/reading.json`. Samples named `fp-` run this way.
- **Changing a plan:** with a plan open, the chat changes it ("make the kitchen 4 m wide"). Each change is a new run; the earlier plan stays as it was.
- **Downloads:** `GET /api/runs/{id}/plan.dxf` serves the drawing; `GET /api/runs/{id}/design` lists the chat turns that led to the plan.
- **No credit:** "The model provider refused the call (RateLimitError)" means a rate limit or no credit on the provider account. `uv run python -m edp_gateway usage` and the usage log have the provider's message; nothing ran.
- **Settings:** wall, door, window and storey sizes are illustrative (OD-80).
- **Runs on disk:** floor-plan runs are kept in `checkpoints_floorplan.sqlite` in the data folder, next to `checkpoints.sqlite`, and are listed with the other runs.

## Back up and restore

Back up when no run is in progress (the runs list shows none running), or stop the server first. Each database is copied consistently with the SQLite backup API, including changes still in its `-wal` file, but the folder as a whole is not one snapshot while runs are writing.

```
uv run python -m edp_orchestrator.backup backup  --data-dir var/console --out backups/console-2026-11-27.zip
uv run python -m edp_orchestrator.backup verify  --archive backups/console-2026-11-27.zip
uv run python -m edp_orchestrator.backup restore --archive backups/console-2026-11-27.zip --data-dir var/console-restored
```

- The archive is a zip with a manifest (`edp-backup.json`): each file's path, size and SHA-256. `verify` checks every file without extracting.
- `restore` only writes into a new or empty folder, checks every hash, refuses unsafe paths, refuses a member whose size in the zip differs from the manifest, stops copying a member as soon as it passes its listed size, refuses an archive larger than the free space, extracts into a staging folder first and runs `PRAGMA integrity_check` on every database. A failed restore leaves nothing behind.
- **Restore only archives from a trusted source**: archives this tool made, kept where only the operator can write them. The hashes sit in the same archive, so they catch damage, not tampering. The run state in `checkpoints.sqlite` is deserialised by LangGraph when the console reads a run, and that serializer can import and call what the data names: a crafted or altered archive can run code as the operator once the console starts on the restored folder. Never restore an archive received from someone else or found on a shared drive. Authenticating the archive (a signature or MAC over the manifest) needs a key decision and is a follow-up (security review finding 11).
- Then start the console on the restored folder (`--data-dir var/console-restored`).
- Archives hold client uploads and are not encrypted: keep them where the data folder may be kept.

Drilled 2026-11-26 on a copy of an earlier demo data folder (4 runs, 449 files): backup of 447 files (8.5 MB; 3.0 MB of WAL data included through the backup API, the `-wal` and `-shm` files skipped) into a 1.6 MB archive; `verify` and `restore` passed, all four databases `ok`; a new console on the restored folder listed the same 4 runs with identical views and served 3 reports byte for byte. Wall times including `uv run` start-up: backup 20.6 s, verify 25.3 s, restore 30.4 s (7.2 s and 10.6 s inside the commands). CI version: `orchestrator/tests/test_platform_backup.py`.

## Solver not found

Block 6 fails with the flag `SOLVER_UNAVAILABLE` ("CalculiX not found: set EDP_CCX to the ccx executable", or "Gmsh not found: set EDP_GMSH_PYTHON ..."), and the run is `stopped` at `b6_solvers`.

1. Install the tools as in [local-environment.md §3a](../setup/local-environment.md) (`tools/conda-fem`, `tools/gmsh-venv`, found automatically), or set `EDP_CCX` and `EDP_GMSH_PYTHON` to their paths in the environment the server starts from.
2. Restart the server (the setting is read from the server's environment).
3. Resume the run (above).

## No model key

Without a model key, drawings and models (DXF, DWG, vector PDF, STEP, STL) still run through every block. What changes:

- The chat panel says "Set OPENAI_API_KEY in .env to ask questions" (`GET /api/chat` returns `available: false`; asking returns 503).
- Block 8 writes its report from the templates, without the narrative rewrite.
- Scans and images cannot be read: block 1 reads them with the vision model through the Model Gateway (ADR-0007).

To turn models on, copy `.env.example` to `.env` in the repository root, set `OPENAI_API_KEY` and the model names (`EDP_LLM_MODEL_TEXT`, `_VISION`, `_CODE`, `_JUDGE`; OD-37, OD-43), and restart the server. Never put the key anywhere else, and never commit `.env`. Spend is shown by `GET /api/usage`.

## Clean the data folder

1. Back up first if anything in it may be needed (above).
2. Stop the server (Windows keeps the SQLite files locked while it runs).
3. Delete the folder, for example `Remove-Item -Recurse -Force var\console` in PowerShell, or start the server with a new `--data-dir`.

Deleting the folder removes every run, upload, report, review record and model-usage record in it; it cannot be undone without a backup.
