# ADR-0013: Gateway guardrails: Presidio redaction for client data, a deterministic nightly benchmark; NeMo Guardrails and Langfuse deferred

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-30 |
| Phase | Phase 1, Model Gateway (plan §6 Phase 1) |

## Context

Plan Phase 1 builds the Model Gateway with "prompt and response guardrails, nightly benchmark job" on "LiteLLM proxy, vLLM, step-ca, Keycloak, NeMo Guardrails, Presidio, Langfuse, DeepEval". Plan §4.1 names NeMo Guardrails and Presidio for "Prompt-injection screening, PII redaction on prompts and logs", Langfuse for "Self-hosted traces, prompt versions, cost", and DeepEval for benchmark scores.

[ADR-0009](0009-model-gateway-in-process.md) built the gateway in-process with deterministic redaction and an injection guard in place of Presidio and NeMo Guardrails (OD-51), and left the nightly benchmark unbuilt. Since then:

- OD-39: client drawings may go to the API for the POC, but client-identifying information and personal data must not. Console uploads are `data_class="client"` by default (`edp_orchestrator.server`).
- OD-21: no containers, so no services that need one.
- OD-66: DeepEval was not added for the block 8 judge because it brings its own model client and telemetry, which ADR-0009 does not allow without review.

## Options considered

| Option | Source | Notes |
|---|---|---|
| A. Presidio after the deterministic rules, for client data only | plan §4.1, this ADR | MIT library, in-process; needs a spaCy model |
| B. Presidio on every call | plan §4.1 | Adds latency to synthetic runs and evaluation suites, whose text names nobody |
| C. Deterministic rules only (ADR-0009) | OD-51 | No name detection outside labelled title-block fields |
| D. Benchmark with DeepEval | plan §4.1 | Own model client and telemetry (OD-66); would need a second path to the API besides the gateway |
| E. Benchmark of fixed synthetic tasks through the gateway, deterministic checks | this ADR | No new dependency; every call is logged and budgeted like a block call |
| F. NeMo Guardrails now | plan Phase 1, §4.1 | No conda package (owner brief for this round, not re-checked); a heavy dependency stack; its LLM rails need the API key and would call the model outside the gateway's own path |
| G. Langfuse now | plan §4.1 | Needs its own server and database; OD-21 rules out containers |

## Decision

Proposed: **A** and **E**; **F** and **G** deferred.

### Presidio redaction (`edp_gateway/pii.py`)

- Runs after the deterministic rules (`redact.py`), only when `data_class` is `client`, on the instructions, every untrusted input, the user request, embedding texts and the error message logged for a failed call.
- spaCy model `en_core_web_lg` 3.8.0, installed from `https://github.com/explosion/spacy-models/releases/download/en_core_web_lg-3.8.0/en_core_web_lg-3.8.0-py3-none-any.whl` (sha256 `293e9547a655b25499198ab15a525b05b9407a75f10255e405e8c3854329ab63`, pinned in `uv.lock`). Package licence MIT (wheel metadata and `meta.json`). Its `LICENSES_SOURCES` names its training sources: OntoNotes 5 "commercial (licensed by Explosion)", ClearNLP (citation only), WordNet 3.0 License, and a CC0 source. The wheel is 400 MB.
- Smaller models were measured first and rejected (one Presidio pass per text, `PERSON` plus the entities below):

  | Model | Golden drawings (104 texts) | Block 8 masked report text (9 texts from its tests) | Known names found |
  |---|---|---|---|
  | `en_core_web_sm` | 0 hits | 36 hits, such as `mm`, `kN. Hold`, `{c7`, `{c3}`: the narrative's placeholders broke and `test_all_three_sections_with_an_envelope` failed | 5 of 5 |
  | `en_core_web_md` | 135 hits, such as `ISO 2768-m`, `AISI 304`, `ASME` | 33 hits | 5 of 5 |
  | `en_core_web_lg` | 0 hits | 6 hits: `SALib Sobol`, `Saltelli` (method names that are also authors' names) | 5 of 5 |

  `sm` also took `TOLERANCE ISO` as a person in `ALL DIMENSIONS IN MM. GENERAL TOLERANCE ISO 2768-mK.`; `lg` did not.
- Entities: `PERSON`, `EMAIL_ADDRESS`, `PHONE_NUMBER`, `IP_ADDRESS`, `CREDIT_CARD`, `IBAN_CODE`, `US_SSN`. Presidio's other default entities hit engineering text on the golden drawings: `ORGANIZATION` took the drawing-number prefix, `LOCATION` took `MM`, `DATE_TIME` took `2768` (ISO 2768), `US_DRIVER_LICENSE` took material grades such as `A36`. They are left out. A starting choice, not a plan value (OD-78).
- Presidio's own score threshold (none): every hit is replaced with `[REDACTED:<ENTITY>]`.
- The usage log records what was removed as counts by kind (`presidio:PERSON: 2`), never values, and the time spent in Presidio per call (`pii_ms`, a new column added to older logs on open).
- The engine loads once per process, on the first client call, behind a lock. Presidio would download a missing spaCy model at run time; the gateway checks that the model is installed first and never downloads. If Presidio cannot load, client calls are refused (`PiiRedactionUnavailable`), never sent unscreened; synthetic and internal calls go on.

Measured on this machine with a fake backend (2026-11-30): the first client call in a process takes about 5.4 s (loading); after that Presidio adds a median 9.5 ms per call (p95 13.3 ms) on the golden drawings and 12.6 ms (p95 33.0 ms) on block 8's report text.

### Nightly benchmark (`edp_gateway/benchmark.py`, `python -m edp_gateway benchmark`)

- Five fixed synthetic tasks: two for `text` (extract four plate fields from a note; rewrite the note keeping its numbers), two for `judge` (a faithful rewrite and one with a changed number), one for `vision` (count three squares in a PNG built in code). A role without a model is skipped and named.
- Calls go through `Gateway.complete` with `service="gateway-benchmark"`, `data_class="synthetic"`, prompt versions `bench-1-<task>`, and a run id, so the usage log, budget and redaction all apply.
- Checks are deterministic: `valid_output` (JSON matching the task's model), `fields_exact`, `numbers_unchanged` (same multiset of numbers as the input). No model grades a model.
- Output: `benchmark-<UTC timestamp>.json` with each task's checks, reply, status and wall time, the roles skipped, and a usage summary for the run (calls, statuses, tokens and cost by role). Exit 0 all passed, 1 a task failed, 2 nothing ran. Without `OPENAI_API_KEY` it says so, makes no call, and still writes a `skipped` result.
- Scheduling is documented in the gateway README (a Windows Task Scheduler `schtasks` line); the repository does not create the task.
- DeepEval is not added, for the reason in OD-66: it brings its own model client and telemetry.

## Consequences

- Plan §4.1 "PII redaction on prompts and logs" is met for client data with Presidio in addition to the ADR-0009 rules; the logs hold counts, not values.
- Known limits: names of cited methods' authors (`Saltelli`, `Sobol`) are redacted from client-data report text; a 10-digit part number can be taken as a phone number; replies are not screened (they are not logged either); internal data is not screened by Presidio.
- The workspace gains spaCy, Presidio and their dependencies (27 distributions plus the model); all pass the licence gate without new exceptions. `shellingham` (via typer, through spaCy) is the first installed distribution under ISC, which the policy lists as allowed but not named in plan §9 (OD-31).
- Every installation downloads the 400 MB model wheel.
- The benchmark adds five small model calls per night when all three roles are configured, counted against `EDP_LLM_BUDGET_USD` (OD-50).
- Prompt-injection screening stays the ADR-0009 pattern guard; there are no response rails.

## Open items

- OD-78: entity list, model choice, client-only scope (internal data?), score threshold, benchmark tasks and expected answers, schedule time; NeMo Guardrails and Langfuse deferred.
- OD-51: image masking for client drawings (client images are still refused).
- OD-66: DeepEval.
- OD-31: ISC and other licences not named in plan §9.
- Who accepts this ADR: not specified in plan or deck (see [README.md](README.md)).

## Sources

- Plan §4.1 (NeMo Guardrails, Presidio, Langfuse, DeepEval rows), §6 Phase 1 (Model Gateway).
- OD-21, OD-31, OD-39, OD-43, OD-50, OD-51, OD-66, OD-78; ADR-0009.
