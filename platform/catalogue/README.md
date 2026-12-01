# Data Catalogue

**Status: Phase 1 local adapter built** ([ADR-0008](../../docs/adr/0008-local-first-adapters.md)).

| Built | Source |
|---|---|
| Artifact registry (run, block, version, kind, URI, schema version) | plan Phase 1 |
| Element-level lineage: every source locator of every artifact, in order; trace back from a file (`derived_from`) | plan Phase 1, principle 1 |
| `catalogue.lineage.recorded` event | plan Appendix B |
| HTTP: `GET /runs/{id}/artifacts`, `GET /artifacts/{id}/lineage`, `GET /files/{id}/derived` | |
| Element-level lineage export, JSONL and OpenLineage RunEvents (below) | plan Phase 6 Audit task 1; AC-P6-05 |

**Cited answers (2026-11-25)**, `edp_catalogue.answer`: the run's artifacts become numbered facts, each with its source handles; the model is asked through the Model Gateway to answer only from them and to cite their ids. Citations are checked: ids that are not facts are dropped and flagged `UNKNOWN_CITATION`; an answer that claims support but cites nothing is flagged `UNCITED_ANSWER`. Served to the console as `POST /api/runs/{id}/chat`.

**Lineage export (2026-11-26)**, `edp_catalogue.lineage` (plan Phase 6 Audit task 1; AC-P6-05): one record per output item of a run, with run id, item id (`<artifact id>#<JSON pointer>`), artifact kind, URI and schema version, block and block version, source locators, model calls and the reviewer's decision. The orchestrator supplies the run's block history (`edp_orchestrator.audit`); the console serves it as `GET /api/runs/{id}/lineage` (JSON), `lineage.jsonl` (download) and `openlineage.json`.

| Artifact kind | Records besides the artifact itself |
|---|---|
| `geometry` | title-block fields, solids. Drawing entities are counted (`elements_not_listed`), not listed, unless asked for (`?entities=true`): a drawing has hundreds to thousands, and each entity's locator is the entity itself |
| `design_graph` | nodes (edges have no locators) |
| `cad_script` | parameters |
| `solver_runs` | solver runs (load-case row, material row) |
| `margins` | margins (governing location, load-case row) |
| `envelope` | envelopes, design variables, DoE points, boundaries; the predicted curve is counted, not listed |
| `report` | numeric claims, located through their `run_store_ref` (the nearest object around the cited value that has locators), and sections (the claims they cite) |
| other JSON kinds | each top-level list of objects |
| files (`docx`, `pdf`, `step`), stub and skipped outputs | artifact record only |

`source_level` says where an element's locators come from: `element` (its own), `inherited` (what it cites or sits in), or `artifact` (none of its own: the artifact's locators, so no record is left without one, plan principle 1). A claim citing a run parameter or a domain-pack file has no run artifact to point at and falls back to `artifact`.

Model used and prompt version come from `BlockResult.metrics["model_calls"]`, the convention for every block that calls a model: `[{"purpose", "model", "prompt_version", "data_class"}]`; empty when the block made no model call. `review` is `approve` or `reject` with the reviewer and time for a block that stopped for review, or `pending` while the run waits.

OpenLineage: `openlineage_events` writes RunEvent JSON in the shape of the OpenLineage 2-0-2 spec by hand (the `openlineage-python` client is not installed). START and COMPLETE per block run (job namespace `edp`, job name = block name, datasets named by artifact URI: namespace `scheme://authority`, name the path), each with a parent run facet pointing at the pipeline run (job `pipeline`), which has its own START and, once finished, COMPLETE or ABORT (rejected). Run ids are UUIDv5 derived from the EDP run id and block. A custom run facet `edp_block` carries block version, status, model calls and review. The producer URI and the custom facet's schema URL are URNs chosen here (no EDP schema is hosted): starting values, not plan values (OD-70). Nothing is sent to Marquez.

Not built yet: the vector index (embeddings, OD-42), so cited answers cover one run, not the whole catalogue; sending the OpenLineage events to Marquez (no Marquez in the POC, OD-21); PostgreSQL instead of SQLite (OD-21); the console view of the audit trail and the highlight of an item's source on the drawing (Audit task 2, AC-P6-06).
