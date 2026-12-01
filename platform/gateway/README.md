# Model Gateway

**Status: built for the POC (2026-11-25)**, as an in-process library ([ADR-0009](../../docs/adr/0009-model-gateway-in-process.md)); Presidio redaction and the nightly benchmark added 2026-11-30 ([ADR-0013](../../docs/adr/0013-gateway-redaction-and-benchmark.md), proposed). Plan Phase 1: "Model routing, per-service tokens, mTLS between services and gateway, usage logging, prompt and response guardrails, nightly benchmark job".

The gateway is the only code that holds the OpenAI key or calls a model. Blocks call it like this:

```python
from edp_gateway import CompletionRequest, Gateway, GatewayConfig

gw = Gateway(GatewayConfig.load())  # reads .env; the key never leaves the backend
res = gw.complete(
    CompletionRequest(
        service="b2_interpretation",
        role="text",
        prompt_version="notes-1",
        data_class="synthetic",
        instructions="Extract the material and finish from the notes.",  # trusted, versioned
        inputs=[note_text],  # untrusted: sent as <data>
        run_id=run_id,
    ),
    output_model=NotesModel,  # pydantic model: JSON schema out, validated reply in
)
res.parsed, res.usage.cost_usd, res.flags
gw.embed("b3_knowledge_graph", texts, data_class="synthetic").vectors
```

## What every call goes through

| Step | What | Source |
|---|---|---|
| Routing | Role `text`, `vision`, `code`, `judge` to `EDP_LLM_MODEL_*`; embeddings to `EDP_EMBEDDING_MODEL` | OD-43, OD-42 |
| Images | Client-data images refused until title-block masking exists | OD-39, OD-51 |
| Redaction | `EDP_REDACT_TERMS`, e-mails, phone numbers (8+ digits), identifying title-block labels; plain numbers and tolerances untouched | OD-39, organisation policy, OD-51 |
| Presidio (client data only) | After the rules above, for `data_class="client"` and any class other than `synthetic` or `internal` (an unknown class is screened, not skipped): Presidio with spaCy `en_core_web_lg`, entities `PERSON`, `EMAIL_ADDRESS`, `PHONE_NUMBER`, `IP_ADDRESS`, `CREDIT_CARD`, `IBAN_CODE`, `US_SSN`, replaced by `[REDACTED:<ENTITY>]`. Loads once per process on the first client call; if it cannot load, client calls are refused. Error messages of client calls are redacted the same way before they are logged | plan §4.1 Presidio, ADR-0013, OD-78 |
| Injection guard | Untrusted text only inside `<data>`; screened for known phrasings (flag, not block); no tool calls | plan §10 risk 7, OD-51 |
| Budget | Refuse once logged spend reaches `EDP_LLM_BUDGET_USD` (blank: no limit) | plan §4.1 "budgets", OD-50 |
| Call | LiteLLM SDK; JSON-schema output validated against the caller's model | plan §4.1 |
| Usage log | SQLite `<EDP_DATA_DIR>/gateway/usage.sqlite`: tokens, cost, latency, flags, prompt hash, redaction counts by kind (Presidio kinds as `presidio:<ENTITY>`), time spent in Presidio (`pii_ms`); no prompt text and no redacted values | plan Phase 1 exit criterion, plan §4.1 |

Cost comes from LiteLLM's bundled model cost map (pinned by `uv.lock`, never fetched): gpt-5.5 5e-06 USD per input token, 3e-05 per output token; text-embedding-3-large 1.3e-07 per input token (LiteLLM 1.111.0).

Flags on results use the contract's `Flag`: `PROMPT_INJECTION_SUSPECTED` (review), `REDACTED` (info), `COST_UNKNOWN` (info).

## Commands

```bash
uv run python -m edp_gateway check   # one tiny synthetic call per role + one embedding; never prints the key
uv run python -m edp_gateway usage   # spend and totals from the usage log
uv run python -m edp_gateway benchmark [--out DIR]   # nightly benchmark; result in DIR or <EDP_DATA_DIR>/gateway/benchmark
```

### Presidio cost per call (measured 2026-11-30, this machine, fake backend)

| What | Time |
|---|---|
| First client call in a process (loads Presidio and `en_core_web_lg`) | about 5.4 s |
| Added per client call, 104 golden drawings (median 125 characters of text each) | median 9.5 ms, p95 13.3 ms |
| Added per client call, block 8 masked report text (median 496 characters) | median 12.6 ms, p95 33.0 ms |
| Synthetic and internal calls | 0 (Presidio not run) |

`en_core_web_lg` is a 400 MB wheel. `en_core_web_sm` and `en_core_web_md` were measured and rejected: they tagged units, placeholders or standard names as persons (ADR-0013).

## Nightly benchmark

`python -m edp_gateway benchmark` sends a fixed set of synthetic tasks through the gateway for each benchmarked role that has a model (`text`, `judge`, `vision`), under service `gateway-benchmark`, so routing, redaction, budget and usage log all apply. Scoring is deterministic only:

| Task | Role | Checks |
|---|---|---|
| `text-extract-plate` | text | `valid_output`, `fields_exact` (material, thickness, hole count, hole diameter) |
| `text-rewrite-keep-numbers` | text | `valid_output`, `numbers_unchanged` (same numbers as the input, no more, no fewer) |
| `judge-faithful` | judge | `valid_output`, `fields_exact` (`faithful` true) |
| `judge-number-changed` | judge | `valid_output`, `fields_exact` (`faithful` false: one number changed) |
| `vision-count-squares` | vision | `valid_output`, `fields_exact` (3 squares in a generated PNG) |

It writes `benchmark-<UTC timestamp>.json` with each task's checks, reply, status and time, the roles skipped, and a usage summary (calls, statuses, tokens and cost by role). Exit code 0: every task passed; 1: a task failed; 2: nothing ran (no `OPENAI_API_KEY`, or no benchmarked role configured). A skipped night still writes a result file that says why. Tasks and expected answers are starting choices (OD-78); DeepEval is not used (ADR-0013).

Scheduling (not set up by the repository; run once in a Windows command prompt, with the repository folder in place of `<repo>`; 02:00 is a starting value, OD-78):

```bat
schtasks /Create /SC DAILY /ST 02:00 /TN "EDP gateway benchmark" /TR "cmd /c cd /d <repo> && (if not exist var\gateway\benchmark mkdir var\gateway\benchmark) && uv run --frozen python -m edp_gateway benchmark >> var\gateway\benchmark\task.log 2>&1"
```

`schtasks` limits `/TR` to 261 characters; with a long repository path, put the same command in a `.cmd` file and point `/TR` at that file. The task runs only while that user is logged on unless it is created with `/RU`; `uv` must be on that user's `PATH`. Check it with `schtasks /Query /TN "EDP gateway benchmark" /V /FO LIST`; remove it with `schtasks /Delete /TN "EDP gateway benchmark"`. Each night costs a few small model calls (5 with all three roles configured), counted against `EDP_LLM_BUDGET_USD`.

## Settings (`.env`)

| Variable | Meaning |
|---|---|
| `OPENAI_API_KEY` | Never committed, printed or logged |
| `EDP_LLM_MODEL_TEXT`, `_VISION`, `_CODE`, `_JUDGE` | gpt-5.5 (OD-43) |
| `EDP_EMBEDDING_MODEL` | text-embedding-3-large (OD-42) |
| `EDP_LLM_BUDGET_USD` | Blank: no limit (OD-50) |
| `EDP_LLM_TIMEOUT_S`, `EDP_LLM_MAX_RETRIES` | Blank: LiteLLM defaults (OD-50) |
| `EDP_REDACT_TERMS` | Comma-separated client and company names to remove; kept only in `.env` |

## Not built yet

- mTLS and per-service credentials: not applicable in-process (ADR-0009).
- NeMo Guardrails and Langfuse (plan Phase 1, §4.1): deferred (ADR-0013, OD-78).
- DeepEval for benchmark scores: not added (ADR-0013, OD-66).
- Title-block masking for client images (OD-51): client images are still refused.
- Presidio on response text: replies are not screened; they are not logged either.
