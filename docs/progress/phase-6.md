# Phase 6 log: Insight report (block 8), audit trail and R1 hardening

| | |
|---|---|
| Plan reference | plan §6 Phase 6 (4 weeks, R1); deck slides 40, 56, 59 |
| Status | In progress. Descriptive and diagnostic report with fact check, DOCX and PDF, envelope section, LLM narrative and advisory LLM judge (first form, no live model run) built for the construction slice; element-level lineage export and OpenLineage events built; console views for envelope, script, audit trail and review queue built; hardening performed and recorded for the local POC; locked signed copies with a SHA-256 manifest built in a first form 2026-11-30 (§14, OD-77). DeepEval, report versions, PDF/A, a cryptographic signature and an OS sandbox for generated code not built |
| Last updated | 2026-11-30 |

## 1. What was built

| Item | Where |
|---|---|
| `edp-b8-report` block: Run Store from the run's artifacts plus the domain-pack files, compose, fact check, DOCX | `blocks/b8_report/` |
| Fact checker: claim references resolve to the same value; no unknown claim ids; every number in the text is a cited claim's printed form (numbers wholly inside an identifier are skipped; whole-token matching since 2026-11-27, §9); no unfilled placeholders | `edp_b8_report.factcheck` |
| Report text from fixed templates; numbers inserted by code; diagnostic: the anchor hole nearest the peak | `edp_b8_report.compose` |
| DOCX with a "DRAFT: not signed off" line, run and pack hashes, seven sections, and a claims table with each figure's Run Store reference | `edp_b8_report.docx_writer` |
| Sign-off as a review stop (`SIGN_OFF_REQUIRED`); a failed fact check fails the run so it cannot be approved past (AC-P6-03) | `InsightReport.run` |
| Locked signed copy written once on approval of the sign-off stop, with a SHA-256 manifest (2026-11-30, §14, OD-77) | `edp_orchestrator.signoff`, `edp_b8_report.signed` |
| Console design check (2026-11-26): editable model, margin, report with fact-check count, DOCX download, sign-off; generated model in the 3D viewer with the peak-stress point; **change the thickness and run again** as a new run, the report citing the changed value from the run's parameters next to the drawing's value | `console/src/components/Results.tsx`, `edp_orchestrator.server` (`/model`, `/report.docx`, `/rerun`), `edp_kit.overrides` |

## 2. Exit criteria (acceptance-criteria.md §7)

| ID | Status |
|---|---|
| AC-P6-01 numeric claim verification 100 % | **Met on the slice**: every claim is checked against the Run Store before release; 21 of 21 on the base-plate run (before block 7). The envelope section's figures are claims too (§6). The fact checker now reads numbers as written and matches identifiers as whole tokens (§9) |
| AC-P6-02 numbers inserted from the Run Store by code | **Met by construction**: templates hold placeholders only, and the checker rejects any number that is not a cited claim. With the LLM narrative the model sees and types no figure: claims and digit tokens are masked and code fills them (§8). Not checked: numbers inside block 7's free text, printed as identifiers (OD-73) |
| AC-P6-03 a fact-check failure blocks the report | **Met**: no DOCX or PDF is written and the run fails; the check runs on the final, narrated text (test with a faulty substitution) |
| AC-P6-04 DeepEval faithfulness | **Partly built**: an advisory LLM judge through the Model Gateway returns faithful, unsupported and score per narrated section (§8, OD-66). Not DeepEval (ADR-0009 review needed), no thresholds (TBD-AC-6), tested with a fake backend only; not yet measured on a live model |
| AC-P6-05 lineage export | **Built and tested on stub and synthetic runs, and on a copy of earlier demo runs** (§10): one record per output item with locators, block, version, model calls and reviewer; OpenLineage RunEvents written, not sent (no Marquez, OD-21). Measurement method TBD-AC-12; identifiers OD-70. No block other than block 8 records `model_calls` yet, and block 8 only with a configured gateway. Since 2026-11-30 the signed DOCX, PDF and manifest are catalogue artifacts of block 8 (`signed_docx`, `signed_pdf`, `signed_manifest`) and appear in the audit trail with the approval (§14); tested with the platform sign-off tests, not re-measured on a demo run |
| AC-P6-06 console highlight of every item | **In progress**: drawing items, chat citations, script parameters (block 4) and audit-trail records highlight their source on the drawing (§11). Not measured item by item (TBD-AC-12) |
| AC-P6-07 console completion | **In progress, most views present**: live pipeline map, drawing workspace with layers, 3D viewer, chat, margins and failure envelope, read-only script view, files (DOCX, PDF, lineage downloads), audit trail, review queue with Resume (§11); since 2026-11-30 the signed copy and its hash after sign-off (§14; not checked in a browser by the coordinator). Not built: chat with run plans, a script editor (read-only only), stress contour plot, report versions |
| AC-P6-08 hardening | **Performed and recorded for the local POC** (§7; OD-67; no numeric target, TBD-AC-11): load test, chaos test and a real-pipeline drill, security review (14 findings), backup and restore drill, runbook. Still open: file and network isolation for generated code (OS sandbox), the chat's injection guard flags but does not block, single tenant only |

## 3. Found while building

- On the first real run the checker blocked the report: the envelope text said "(block 7)", a number with no Run Store source. The text now says "the surrogate and failure-envelope block". This is the behaviour the deck asks for (slide 40, "A mismatch blocks release").
- A placeholder with an upper-case name (`{mat.E}`) was left unfilled and was not caught, because it holds no digits. The placeholder pattern now accepts upper case, and the checker rejects any `{` or `}` left in the text.

## 4. Verification

See [phase-4.md](phase-4.md) §5 for the CI run and the end-to-end run, which cover this block.

## 4a. Demo 4 in the console (2026-11-26)

On `con-iso-base_plate-003` (580 × 290 × 15 mm, S355JR, illustrative 100 kN uplift), in the browser:

| Step | Result |
|---|---|
| Run the sample | Model, margin **0.36** (986 MPa against 355 MPa), block 6 stops for review |
| Thickness 30 mm, Run again | New run: margin **1.34** (258 MPa against 345 MPa, the 16–40 mm yield band), "Was 0.36 at 15 mm" shown; no stop at block 6 |
| Report | 22 of 22 figures traced; inputs say "thickness set to 30 mm for this run, where the drawing says 15 mm"; flags say the drawing must be revised before issue |
| Sign off | Run completed |

The 30 mm mesh is coarser (element size 15 to 3.75 mm, 9,438 elements), because element size follows the thickness; the convergence study is still open (OD-57).

The demo script, with setup steps, timings and expected questions, is [../demo/r1-demo.md](../demo/r1-demo.md).

## 5. Still open

Predictive and prescriptive levels (Release 2); DeepEval metrics and thresholds for the LLM judge (OD-66, TBD-AC-6) and a live-model evaluation of the narrative; report versions per audience (deck slide 59); for signed copies (first form built, §14): PDF/A, who may sign, the Fabric `final` zone and branch protection, a cryptographic signature, and signing through the MCP path (OD-77, OD-61); the sign-off wording (OD-40, OD-61); envelope plots in the report (plan §4.2 matplotlib / Plotly); font licences in the PDF (OD-71); `Report.format` for two formats (OD-72); a free script editor and the report studio in the console; Marquez (OD-21); an OS sandbox for generated code (OD-67). Status of each section below.

## 6. Envelope section and PDF (2026-11-27)

- Block 8 accepts `envelope` (plan §2.1 B7 to B8). The Run Store gains `envelope` (block 7's `Envelopes` record as stored), `envelope_counts` (DoE points per role, counted by block 8 from `envelope:/envelopes/<k>/points`) and `acceptance` (AC-P5-02 hold-out error at most 0.05, plan Phase 5 exit criteria, acceptance-criteria.md §6).
- Envelope section (`edp_b8_report/envelope.py`), per load case: DoE method and counts, variable ranges and nominal, surrogate method and target, hold-out error against the AC-P5-02 target (within or above), interval level and observed coverage on N hold-out and spot-check points (no calibration verdict: TBD-AC-5), registry URI, each boundary with its uncertainty band, Sobol S1/ST and samples, spot-check solver margins, the illustrative-load note (OD-56), block 7's assumptions. Every number is a claim checked by the fact checker. The summary gains one sentence for the first boundary. A hold-out error above target is noted in the flags section text; no new block flag. Block 7's free text is printed as written and its numbers are not checked (OD-73).
- Missing or `stub://` envelope: "Not computed: the surrogate and failure-envelope block is not built yet." `skipped://`: "Not computed: ... passed this run through." Envelope inputs are optional, so a placeholder envelope does not make block 8 pass the run through. A malformed envelope blocks (`BAD_ENVELOPE`).
- PDF (`pdf_writer.py`, Typst via the `typst` package, Apache-2.0; plan §4.2 "WeasyPrint or Typst"; [ADR-0011](../adr/0011-pdf-reports-with-typst.md)). Same content as the DOCX through a shared `layout.py`. All text enters the source as escaped Typst string literals. No `@preview` imports; system fonts ignored; the wheel's fonts are embedded (their licences not yet reviewed, OD-71). Written only when the fact check passes; artifact kind `pdf`. `Report.format` still says `docx` (OD-72). The console downloads it at `GET /api/runs/{id}/report.pdf`.

Verified (builder's run): `uv run --frozen pytest blocks/b8_report` 17 passed at that stage (13 new in `test_b8_envelope_pdf.py`, hand-built `Envelopes` fixtures: fact check passes, a changed envelope value or a typed number blocks, PDF starts with %PDF, pypdfium2 text holds every section, the draft line and the metadata); ruff, mypy clean; CLI demo on con-iso-base_plate-003: margin 0.36 and a 2-page PDF; licence gate PASSED.

## 7. Hardening (2026-11-26 to 2026-11-27)

Plan Phase 6 "Hardening"; AC-P6-08 (no numeric target, TBD-AC-11; recording method TBD-AC-12); scope OD-67.

| Item | Where | Result |
|---|---|---|
| Chaos: a block raises once mid-run; the run is `stopped` with completed blocks kept, `POST /api/runs/{id}/resume` completes it, and only the failed block runs again | `orchestrator/tests/test_platform_chaos.py` | Pass |
| Chaos: console process hard-killed inside block 4; a new Console on the same data folder lists the run from `console_runs.jsonl` as `stopped` (3 blocks kept, b4 next, not in the review queue) and resumes it to completion | same | Pass |
| Chaos drill on the real pipeline: server killed while block 6 ran CalculiX on `con-iso-base_plate-003.dxf`, restarted, resumed | scratch drill, recorded in [runbooks/console.md](../runbooks/console.md) | `stopped` after restart with b1 to b5 kept; b6 ran once; approvals at b6 and b7; b8 sign-off stop with margin 0.36 and a PDF; 151 s from kill to end |
| Load: N = 20 concurrent API run requests (half uploads of one drawing, half samples) on a live uvicorn server, stub blocks 0.02 s | `orchestrator/tests/test_platform_load.py` | All complete, unique ids, 8 results, 8 catalogue entries and 8 completed events each, every run in `console_runs.jsonl`; completed in 6.1 to 10.8 s (serial floor 3.2 s). At N = 50 two run-list lines were lost: fixed with `Console.write_lock`, then 3/3 passes (21.2 to 21.8 s). N is a starting value (OD-67, TBD-AC-11) |
| Backup and restore: `python -m edp_orchestrator.backup backup --data-dir X --out Y.zip`, `verify`, `restore --archive Y.zip --data-dir Z` | `edp_orchestrator.backup`; `orchestrator/tests/test_platform_backup.py` | WAL-only data reaches the archive; a restored console lists the same runs and serves the same artifact, report and lineage bytes; unsafe or damaged archives are refused and nothing is left behind. Drill on a copy of a demo folder: 447 files, 4 databases integrity `ok`, 4/4 runs identical |
| Security review: prompt injection (chat, block 8 narrative), sandbox escape (block 5), tenant isolation, path traversal on every file-serving endpoint, cross-site requests | [security/r1-security-review.md](../security/r1-security-review.md); `orchestrator/tests/test_platform_security.py` | 14 findings. Fixed in `edp_orchestrator.server`: artifact traversal, concurrent writes, loopback guard. Fixed later the same day: block 8 keeps the template for injected sections (finding 2, §9); block 5 results can no longer be forged and the time limit ends the process tree on Windows (findings 5, 6); finding 4 partly fixed (below) |
| Block 5 sandbox hardening (findings 4 to 6) | `edp_b5_opencad/{policy,sandbox,checker}.py`; `blocks/b5_opencad/tests/test_b5_policy.py`, `test_b5_sandbox.py` | See below |
| Runbook: start, restart, resume a stopped run, back up and restore, solver not found, no model key, clean data folder | [runbooks/console.md](../runbooks/console.md) | Written; resume and backup steps drilled |

**Block 5 sandbox hardening (2026-11-27).** (1) Static check `edp_b5_opencad/policy.py`: a refused script gives `SCRIPT_REFUSED` (block) and no process starts; only `cadquery` and `math` imports are allowed, escape names and private attributes are refused (block settings drawn from the two templates, not plan values). Every template passes (plate, bracket, and 24 of 24 synthetic drawings through blocks 1, 2 and 4). (2) Runner: `python -I -S` with site-packages only and a minimal environment (`sandbox.minimal_env`). Measured: a server variable is not inherited; importing `edp_gateway` gives `ModuleNotFoundError`. (3) Process tree: a Job Object with KILL_ON_JOB_CLOSE through ctypes; the runner starts suspended, joins the job and is resumed; the job is ended at the limit and after every exit; `taskkill /T /F` is the fallback; POSIX uses a process group (code path written, not run here). With an 8 s limit, `_run` returned after 8.1 s and the child did not survive (before: 12.9 to 14.4 s and the child survived). (4) Results: the runner's report gives only the error text; the STEP is copied out after the tree ends and measured by `checker.py` (validity, solids, volume, bbox, probes, and the STL from the STEP). Figures for plate 003 and the bracket are identical to before. Cost: block 5 about 2 to 3 s slower (back-to-back runs on a shared machine: plate 003 9.71 and 9.81 s before, 12.62 and 12.74 s after; bracket 10.39 and 10.61 s before, 12.42 and 12.52 s after).

**Not prevented** past the static check: reading and writing files outside the run folder, network connections and child processes, as the server's user (an OS sandbox is needed, OD-21, OD-67). A static check of Python is incomplete by nature (for example CadQuery's `text()` font path can still read a file); a POSIX child that calls `setsid` leaves the group; the `taskkill` fallback misses orphans whose parent has exited; the platform packages are unimportable in the runner only because they are editable installs.

Verification: builder's runs: `uv run --frozen pytest orchestrator/tests/test_orchestrator.py orchestrator/tests/test_console_api.py orchestrator/tests/test_no_template_run.py orchestrator/tests/test_platform_*.py platform/catalogue/tests` 53 passed (platform stage 2); ruff, ruff format and mypy clean on `orchestrator/src` and `platform/catalogue`. The block 5 builder's combined run did not finish; the coordinator re-ran `uv run --frozen pytest blocks/b5_opencad orchestrator/tests/test_platform_security.py blocks/b4_generation/tests eval/tests/test_eval_generation.py` on 2026-11-27: exit 0, 72 tests passed (counted from the progress line; no totals line was printed).

## 8. LLM narrative and LLM judge (2026-11-27; Insight tasks 2 and 3, OD-6, OD-66)

- `blocks/b8_report/src/edp_b8_report/narrative.py`. Both calls go through `edp_gateway` (ADR-0009); block 8 imports no model client and reads no key.
- Narrative (deck slide 40 stage 3; AC-P6-02). For the chosen sections (`params["narrative_sections"]`, any of summary, margins, envelope; default `["summary"]`, a starting value), every claim placeholder becomes `{c<n>}` and every other token with a digit becomes `{t<n>}` (part number, load-case id, grade, `OD-56`, `AC-P5-02`, URIs). The model sees no figure. One call with role `text` and prompt `b8-narrative-1`, structured reply. The run's `data_class` (default `client`, OD-39) goes to the gateway.
- Rejection, per section: a digit outside a placeholder, a placeholder the section did not have, a stray brace, a dropped placeholder, a placeholder joined to a letter, digit, sign or another placeholder, a missing section, or `PROMPT_INJECTION_SUSPECTED` on the section's input, the narrative call, the rewrite or the judge call (§9). The template text is kept, an info flag `NARRATIVE_REJECTED` is added, and the reason goes in `metrics.narrative.rejected`.
- Code fills `{c<n>}` with the claim's printed value and `{t<n>}` with the original token. The deterministic fact check runs on the final report and stays blocking (AC-P6-03).
- Judge (OD-6; AC-P6-04): role `judge` (OD-43), prompt `b8-judge-1`; reads each accepted section's masked template beside the masked rewrite and returns `{faithful, unsupported[], score 0-1}` into `metrics.judge`. Advisory, no threshold (TBD-AC-6): an unfaithful verdict adds the info flag `NARRATIVE_JUDGED_UNFAITHFUL` and the text stays.
- Availability: with no key or no text model the template stays with no flag (`metrics.narrative = {source: template, reason}`); a failed call adds `NARRATIVE_FAILED`; `params["narrative"] = false` turns it off.
- Lineage: `metrics.model_calls = [{purpose, model, prompt_version, data_class}]` for each call that returned a result.

Verified (builder's runs, fake backend behind the real Gateway): `pytest blocks/b8_report` 42 passed at that stage; ruff and mypy clean; demo con-iso-base_plate-003 with real blocks 1 to 8 and no gateway: margin 0.36, block 8 flags `[SIGN_OFF_REQUIRED]`, 3 min 43 s (CLI); on that run's Run Store a fake model narrated all three sections and the fact check passed before and after.

Still pending: a live run with a real model (no key in the build clone); DeepEval and a dataset-level faithfulness and hallucination measure (OD-66, TBD-AC-6); whether an unfaithful verdict reverts or blocks; number words are not detected; a swap of two placeholders passes the deterministic check (only the judge can catch it).

## 9. Fact-checker fix and injection rule in block 8 (2026-11-27)

- `factcheck.check()` used to cut identifiers out of the text with plain substring replacement, so a one-letter drawing revision "C" blanked every C and "TBD-AC-5" in the envelope section read as the number -5; the report failed and the run stopped at block 8 (found by the block 7 and platform builders on a test plate). The default revision "-" had the same flaw for hyphens. Numbers are now read from the text as written; `identifier_spans()` finds each identifier only as a whole token, longest first; a number is skipped only when one identifier occurrence holds all of it, so leaving out identifiers can no longer create or change a number. The revision "A" pin in `orchestrator/tests/test_construction_slice.py` is removed.
- `narrative.write()` keeps the template for any section touched by `PROMPT_INJECTION_SUSPECTED` (security review finding 2, plan §10 risk 7); identifiers are masked as whole tokens; a placeholder glued to a letter, digit, sign or another placeholder is rejected.
- Tests: `test_b8_factcheck_identifiers.py`, `test_b8_narrative_injection.py` (fake backend). Builder's run: 74 block 8 tests passed; `test_construction_slice.py` failed once after the pin was removed (a console run ended `stopped`, block not captured, cause unknown), then passed on a full rerun (2 passed, 361 s).
- Still open: an identifier that is itself a plain number (for example revision "2") hides that number anywhere in the report text; when the gateway flags the narrative call, every narrated section keeps its template, clean ones included.

## 10. Audit trail: element-level lineage export (2026-11-26; Audit task 1, AC-P6-05)

| Item | Where |
|---|---|
| Element-level lineage export: one record per output item (artifact record plus elements of its JSON payload), with run id, item id `<artifact id>#<JSON pointer>`, artifact kind/URI/schema version, block and version, block status, source locators, `source_level` (element, inherited, artifact), model calls, review | `edp_catalogue.lineage.lineage_records`, `to_jsonl` |
| Elements per kind: geometry title-block fields and solids (entities counted, listed only on request); design-graph nodes; script parameters; solver runs; margins; envelopes, variables, DoE points, boundaries (curve counted); report claims (located through `run_store_ref`) and sections; other JSON kinds by top-level lists; files, stub and skipped outputs artifact-level only | `edp_catalogue.lineage._elements` |
| Model used and prompt version from `BlockResult.metrics["model_calls"]` = `[{purpose, model, prompt_version, data_class}]` (the convention for every block that calls a model) | `BlockRun.model_calls_of` |
| OpenLineage RunEvents (2-0-2 shape; `openlineage-python` not installed): START and COMPLETE per block run, job namespace `edp`, datasets by artifact URI, ParentRunFacet to a `pipeline` run that has its own START and COMPLETE or ABORT; custom `edp_block` run facet. Nothing sent to Marquez. Identifiers are starting values (OD-70) | `edp_catalogue.lineage.openlineage_events` |
| Review history in the run state (`reviews`: block, decision, reviewer, time), returned in `RunStatus.reviews`; block results also record version, input URIs, start and end times | `edp_orchestrator.graph` |
| Audit input from the checkpoint; old checkpoints recovered from history (times, reviews), inputs recomputed, version from the catalogue | `edp_orchestrator.audit.run_lineage` |
| Console API: `GET /api/runs/{id}/lineage`, `lineage.jsonl`, `openlineage.json`; `GET /api/review-queue`; `GET /api/runs/{id}/report.pdf`; `POST /api/runs/{id}/resume` | `edp_orchestrator.server` |

On a construction run (before block 7 was built): 83 records (10 artifacts, 6 title-block fields, 21 design-graph nodes, 15 script parameters, 1 margin, 1 solver run, 21 report claims, 7 sections: these add up to 82; the 83rd record was not itemised at the time, most likely the geometry's one `solid` element, which `_elements` also emits; the run was not re-measured, review 2026-11-27); every record has a source locator, and report claims trace to drawing handles. Claims that cite a run parameter or a domain-pack file fall back to the report's locators. A copy of 4 earlier demo runs exported with reviewers recovered and 0 records without locators. Verification (builder's run): 38 orchestrator and catalogue tests passed (16 new); ruff, ruff format and mypy clean. The record shape lives in `edp_catalogue.lineage`, not in `edp_contracts`.

## 11. Console views (2026-11-27; AC-P6-06, AC-P6-07)

- **Failure envelope** in the Design check, per load case from block 7: predicted margin against thickness with its 90 % band, the 1.0 threshold, DoE solver runs by role (training, hold-out, spot check), the boundary with its band, and the run's own thickness and block 6 margin. Beside it: hold-out error against the AC-P5-02 target of 5 %, interval coverage with its count, Sobol S1/ST, the illustrative-load label, and a table of the solver runs. The block 7 review stop is approved from the Design check like block 6's.
- **Script**: block 4's script read-only; a parameter click highlights its source dimension on the drawing (AC-P6-06). Values still change only through Try another thickness (a new run); a free script editor is not built.
- **Audit trail** tab: the run's element-level lineage as a filterable table (block, kind, source level, item text, on-drawing only) with reviewer and model columns; a click highlights the record's drawing locators; `lineage.jsonl` and `openlineage.json` download from it.
- **Review queue** (masthead): runs waiting for review across runs, with their flags, and runs stopped mid-block, with **Resume**; an open stopped run shows Resume under the pipeline strip.
- **Report**: PDF next to the DOCX; says quietly when the text came from the templates; shows the LLM judge verdict when block 8 recorded one (verified with stubbed metrics only).
- **Server fix**: the console's one Catalogue SQLite connection, used from request and pipeline threads at once, raised `sqlite3.InterfaceError` and returned wrong rows (found by the e2e tests). The console now uses `LockedCatalogue` (a reentrant lock around every catalogue call). Moving the lock into `edp_catalogue.Catalogue` itself is proposed.

Checked on a real run of con-iso-base_plate-003 (before the block 6 mesh check): block 6 stop (margin 0.36) and block 7 stop (hold-out error 6.3 % above 5 %) approved; envelope boundary 25.2 mm (band 24.1 to 26.7); no horizontal scroll at 1440 or 375 px. Builder's runs: console e2e 12 of 12; `test_console_api.py` 8 passed (read from the progress dots, no totals line). Not built: chat with run plans, a free script editor, stress contour plot, report versions.

## 12. Review stops and repeated block runs (2026-11-27)

A run's Fabric folder held three `b8_report.report.json`, two `.docx` and one `.pdf`. Cause: block 8 writes report.json, report.docx and report.pdf in that order, and `FabricStore.write` makes a new commit folder holding a copy of every earlier file of the run, so one block 8 run leaves 3/2/1 copies. Checkpoint histories and counting stub blocks show each block runs once per run through review stops, approve and reject, restarts, crash and resume, and console reruns. Two problems were fixed in the orchestrator: `resume()` on a run at a review stop or a finished run now raises and runs nothing (the console endpoint already answered 409); `Orchestrator.review(..., block=)` refuses a decision made for a different stop. The console API then closed the double-approve path: `POST /api/runs/{id}/review` pins the decision to the block stopped when the request arrives (or the `block` the console sends, refused with 409 when it is not the stopped block), so a second approval queued for block 6 cannot sign off block 8. The coordinator ran `uv run --frozen pytest orchestrator/tests/test_platform_review_reruns.py` on 2026-11-27: 21 passed, including `test_console_double_approve_does_not_sign_off_block_8` (no longer an expected failure). Stub blocks 7 and 8 now accept the real blocks' input kinds; the block 8 stub still produces only `report`.

## 13. Code review fixes (2026-11-27 review, fixed 2026-11-30)

- Block 5 static check: `match` statements refused outright (a class pattern read `__globals__` through `MatchClass.kwd_attrs` and passed), and string constants that start with `__` refused (security review finding 4).
- Backup restore: member size in the zip must equal the manifest, copies stop one byte past the listed size, the archive must fit the free space, duplicate paths refused; runbook and security review finding 11 say to restore only archives from a trusted source, because LangGraph deserialises checkpoint data. Authenticating archives is a follow-up (needs a key decision).
- Console: a line of `console_runs.jsonl` that does not parse is skipped and logged instead of stopping the server; the next append starts on a new line. Loopback guard: a state-changing request's Origin must be the console's own port or Vite's dev port 5173; any loopback address (127.0.0.2) turns the guard on (security review finding 10). The run-id traversal test now reaches the handlers (finding 9).
- Block 7: a lone band-edge crossing keeps its side (`value_low` optimistic, `value_high` pessimistic); the whole surrogate is registered in MLflow with its transform as params; `one_mesh` re-meshes once after a transient failure and keeps permanent ones; `SURROGATE_FAILED` names the cause and keeps the `DOE_POINT_FAILED` flags.
- Block 6 convergence default factors are now 1.41, 1.0, 0.71 (OD-57); docs say the recorded study predates the high-order optimiser.
- Docs: demo script (coverage count, all three block 7 stop reasons), lineage record count (82 listed of 83), narrative default cited as a starting value (OD-66). Mesh-convergence suite tests generate drawings in a temporary folder instead of skipping without the git-ignored golden set.

## 14. Locked signed copies (2026-11-30; deck slide 77, OD-61, OD-77)

Deck slide 77: "Signed copies are locked". Code: `orchestrator/src/edp_orchestrator/signoff.py`, `blocks/b8_report/src/edp_b8_report/signed.py`; operator steps in [runbooks/console.md](../runbooks/console.md) ("Signed report copies").

- **On approval** of block 8's `SIGN_OFF_REQUIRED` stop, block 8 renders the signed DOCX and PDF once (`render_signed`) from the same report JSON and document metadata as the draft, with the line "Signed off by <reviewer> on <YYYY-MM-DD>. Locked copy: its SHA-256 hashes are recorded in the run's sign-off manifest." in place of the draft line. The wording is a placeholder pending OD-40; the reviewer is the text typed (a role).
- **Manifest**: SHA-256 of the report JSON, the signed and draft DOCX and PDF, every block 8 input and the domain-pack files, with the reviewer text, UTC time and run id, written to the run's dataset in the Data Fabric (cleaned zone). Catalogue kinds `signed_docx`, `signed_pdf`, `signed_manifest`; the manifest's own hash is also kept in the checkpoint's review entry.
- **Locked**: a second sign-off is refused (409); a run id with a signed copy cannot be reused (checked against the Fabric too); `verify` recomputes every hash and lists mismatches. Endpoints `GET /api/runs/{id}/signed`, `/signed/verify`, `/signed.pdf`, `/signed.docx` (404 before sign-off; the files are served only while their hashes match); an empty reviewer answers 422. The console shows the signed copy and its hash; CLI `--approve-as` now signs too.
- Runs made before this change cannot be signed (no stored document metadata): run them again.

Not decided (OD-77): PDF/A; who may sign (today anyone who can reach the local console); the Fabric `final` zone and lakeFS branch protection; a cryptographic signature (today hashes only); the wording (OD-40). MCP calls to block 8 do not sign (OD-69).

Verification: the builder reported 8 tests in `orchestrator/tests/test_platform_signoff.py`. Coordinator, 2026-11-30: run with the block 6 and gateway tests ([phase-5.md](phase-5.md) §9), exit 0; `--collect-only` lists 8 sign-off tests. The console view and a signed demo run were not checked by the coordinator.

## Console layout and visual pass (2026-12-03, branch `ui-ux-polish`)

Problem found at laptop widths and 125 to 150 % zoom: the start card overlapped the pipeline strip (`.workspace-empty` used `align-items: center`, which overflows upwards when the card is taller than its box), step names were cut off or spilled out of their pills, and the masthead broke into two uneven rows.

Done:
- Empty state: safe centring (`margin: auto`, `safe center`) with its own scroll.
- Pipeline stepper: steps share the row by content, two-word titles wrap, pills never narrower than their longest word; `@container pipeline` queries compact it (status line hidden, smaller titles, then icons only, keeping the title of a running, review or failed step). No sideways scroll.
- Masthead: one row down to 72rem; sample picker and Run joined; floor-plan actions in `components/MenuButton.tsx` (WAI-ARIA menu button); POC tag removed; spend chip shows the amount only below 84rem.
- Runs list: one-line names with a tooltip, status stripe per state. Tabs at most two lines. Stopped-run banner on one line.
- Type: Inter Variable (`@fontsource-variable/inter`, OFL-1.1, bundled for offline use, OD-2) replaces Barlow; tabular figures limited to number columns (on the whole page Inter also gave hyphens fixed widths).
- Colour by meaning: green done, teal running/selected, amber review, red failed (stepper, run bar, timeline, runs list); teal download pills; studio backdrop behind a transparent 3D canvas; audit rows stacked; review-queue cards; model-unavailable notice in both chats.
- e2e: "an unreadable upload is refused" now selects the general upload input; the floor-plan DXF input added in `c452d70` made the old selector match two elements (it failed on `main` too).

Files: `console/src/{App.tsx,main.tsx,styles.css,redesign.css,polish.css}`, `console/src/components/{MenuButton.tsx (new),Pipeline.tsx,RunsList.tsx,Viewer3D.tsx,Chat.tsx,DesignChat.tsx}`, `console/e2e/console.spec.ts`, `console/package.json`, `console/package-lock.json`, `console/README.md`.

Verification: `bash scripts/ci/run_ci.sh` exit 0 (ruff, mypy 146 files, 661 passed / 14 skipped, requirements in sync, licence gates, console type check; SBOM and ScanCode skipped, not installed). `npm run test:e2e` 12/12 passed. A Playwright layout check at 375, 768, 1024, 1280x633, 1440, 1536, 1920 and 2560 px, with no run and with a run open, found no sideways scroll on the page or in any element, no overlap of the start card and run bar, no step text outside its pill and no clipped step title.

Pending: the first construction run after a reboot can time out in block 5 (cold `import cadquery` measured about 121 s against the 120 s sandbox limit; about 6 s warm). Warm-up at server start or a different limit needs an owner decision.
