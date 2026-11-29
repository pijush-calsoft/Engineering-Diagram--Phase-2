# Orchestrator

**Status: Phase 1 skeleton built** ([ADR-0001](../docs/adr/0001-orchestrator.md), [ADR-0008](../docs/adr/0008-local-first-adapters.md)).

| Built | Source |
|---|---|
| LangGraph graph: planner node (`run.planned`), then one node per block in R1 pipeline order | plan §2.2, Phase 1, Appendix B |
| Stub blocks 1 to 8 (`stub_blocks()`); outputs carry their inputs' source locators | plan Phase 1 "stub nodes for blocks 1 to 8" |
| SQLite checkpointer. A run that stops on an error resumes from the last completed block, also from a new process | plan Phase 1 exit criterion "Restarting any block mid-run resumes from the checkpoint" |
| Human review: a `needs_review` result pauses the run; `review(run_id, "approve" or "reject", reviewer)` continues or stops it. With `block=`, a decision made for a different stop is refused (the console API always passes the stopped block, so a queued second approval cannot sign off the next stop); `resume(run_id)` refuses a run at a review stop or a finished run | plan Phase 1 "interrupt points for human review", principle 3 |
| Review history: every decision is kept in the run state (`reviews`: block, decision, reviewer, time) and returned in `RunStatus.reviews` | plan Phase 6 Audit task 1 (reviewer in the lineage export) |
| Audit trail for the lineage export (`edp_orchestrator.audit.run_lineage`): per block its version, status, input URIs, start and end times (UTC), model calls (`metrics["model_calls"]`) and review. Runs checkpointed before these fields existed still export: inputs recomputed, version from the Data Catalogue, times and reviews from the checkpoint history | plan Phase 6 Audit task 1; AC-P6-05 |
| Console API additions: `GET /api/runs/{id}/lineage`, `lineage.jsonl`, `openlineage.json`; `GET /api/review-queue` (runs waiting for review, newest first, with the stopping block's flags); `GET /api/runs/{id}/report.pdf` (404 until block 8 writes a PDF); `POST /api/runs/{id}/resume` (a run stopped mid-block, 409 otherwise) | plan Phase 6 Audit task 1, "review queue for flags" (AC-P6-07) |
| Backup and restore of a data folder: `python -m edp_orchestrator.backup backup --data-dir X --out Y.zip`, `verify --archive Y.zip`, `restore --archive Y.zip --data-dir Z`. SQLite files copied with the backup API (WAL changes included), every other file as is, a manifest with SHA-256 per file; restore only into an empty folder, through a staging folder, with zip-slip refusal and `PRAGMA integrity_check` | plan Phase 6 "Hardening" (backup and restore drill); AC-P6-08 |
| Console API hardening: `/api/artifact` serves the cleaned zone only (a `cleaned/../raw` traversal was found and closed); Fabric ingest and the `console_runs.jsonl` append run under `Console.write_lock` (lines were lost at 50 concurrent requests); bound to a loopback address (the default) the server refuses non-loopback Host names and cross-site state-changing requests (`LocalOnly`) | plan Phase 6 "Hardening" (security review, load test); [r1-security-review.md](../docs/security/r1-security-review.md) |
| Hardening tests: chaos (`test_platform_chaos.py`: a block failing once; a console process killed mid-block, then a new console resuming the run), load (`test_platform_load.py`: 20 concurrent API run requests on a live uvicorn server), backup and restore (`test_platform_backup.py`), security review checks (`test_platform_security.py`) | plan Phase 6 "Hardening"; AC-P6-08 |

Operating the console (start, restart, resume a stopped run, back up and restore, solver not found, no model key, clean data folder): [docs/runbooks/console.md](../docs/runbooks/console.md).

Try it:

```
uv run python -m edp_orchestrator --file eval/golden/data/synthetic/syn-iso-plate-000.dxf --data-dir var
```

Not built yet: planning from chat through the Model Gateway (needs OD-43 models); the Postgres checkpointer and Temporal workers (OD-21, Phase 5). The orchestrator does not emit `review.*` events, because Appendix B assigns them to the console.
