# Block 8: Insight, report

**Status: descriptive and diagnostic report built for the construction slice (2026-11-26); envelope section and PDF added (2026-11-27); LLM narrative and LLM judge through the Model Gateway added (2026-11-27).** Package `edp_b8_report`.

Fact-checked reports where every number is inserted from the Run Store by code (plan Phase 6; deck slide 40). Outputs: `report` (JSON, contract schema), `docx` and `pdf`.

| Stage (deck slide 40) | Built |
|---|---|
| Run Store | `margins`, `solver_runs`, the design graph, the title block and the domain-pack files; block 7's `envelope` when there is one, with `envelope_counts` (DoE points per role, counted by block 8) and `acceptance` (the AC-P5-02 target). A pack file whose hash differs from the solver's record stops the report (`PACK_CHANGED`) |
| Insight Builder | Descriptive: margin, stress and displacement per load case. Diagnostic: the anchor hole nearest the peak. Envelope: method, DoE points, hold-out error against the AC-P5-02 target, interval coverage with its count, the boundary with its band, sensitivity (S1, ST), solver spot checks |
| Narrative Writer | Fixed templates; a language model rewrites chosen sections as prose through the Model Gateway, with every number behind a placeholder that code fills in, and an LLM judge checks the rewrite (see below). Without a configured gateway the template text stays |
| Report Assembler | Seven sections (summary, inputs, model, margins, envelope, flags, assumptions), and a DOCX and a PDF with the same content: title, draft line, metadata rows, sections and a claims table giving each figure's Run Store reference (`layout.py`) |
| Review and Export | A failed fact check blocks release (`FACT_CHECK_FAILED`; the run fails; no DOCX or PDF). Otherwise the run stops for engineer sign-off (`SIGN_OFF_REQUIRED`, OD-61) |

The fact check requires that:
- every claim's reference resolves to the same value;
- no section cites an unknown claim;
- every number in the text is the printed form of a claim that section cites; numbers that lie wholly inside an identifier (part number, revision, load-case id, grade) are not read;
- no placeholder is left unfilled.

Numbers are read from the text as written. An identifier counts only where it stands as a whole token (no letter, digit or underscore on either side), longest first, and a number is skipped only when one identifier occurrence holds all of it ("200" in the column section "HEA 200"). So leaving out identifiers can never create or change a number: a one-letter revision "C" is not found inside "TBD-AC-5", the default revision "-" not inside any hyphenated id, "LC-1" not inside "LC-12". (Before 2026-11-27 identifiers were cut out of the text with plain substring replacement, and revision "C" made "TBD-AC-5" read as the number -5.)

## Envelope section

Inputs: the `envelope` artifact (`edp_contracts.artifacts.envelope.Envelopes`). The envelope is optional:

| Envelope input | Envelope section | Rest of the report |
|---|---|---|
| none, or a `stub://` placeholder | "Not computed: the surrogate and failure-envelope block is not built yet." | written as before |
| a `skipped://` placeholder (block 7 passed the run through) | "Not computed: the surrogate and failure-envelope block passed this run through." | written as before |
| an `Envelopes` record | per load case: DoE method and point counts, variable ranges, surrogate method, hold-out error against "at most 0.05" (AC-P5-02, plan Phase 5 exit criteria), interval level and observed coverage on the hold-out and spot-check points (no calibration verdict: TBD-AC-5), registry URI, each boundary with its band, Sobol S1 and ST, each spot check's solver margin, the illustrative-load note (OD-56) and block 7's assumptions. The summary gains one sentence for the first boundary found; the flags section notes a hold-out error above the target | written |
| anything else | | blocked (`BAD_ENVELOPE`) |

A placeholder envelope never makes block 8 pass the run through; a placeholder `margins`, `solver_runs` or `design_graph` still does (`edp_kit.skip_reason`).

Free text block 7 writes (method names, the hold-out error definition, boundary notes, assumptions, the registry URI) is printed as written and treated as an identifier: numbers inside it are not fact-checked (OD-73). Every number block 8 states itself is a claim.

## PDF

`pdf_writer.py`, Typst through the `typst` Python package (Apache-2.0; plan §4.2 "WeasyPrint or Typst"; ADR-0011). Every string goes into the Typst source as a string literal, so markup characters in part numbers or ids are printed, never interpreted. Compiling is offline: no Typst packages are imported, system fonts are ignored, and the fonts inside the wheel (Libertinus Serif, DejaVu Sans Mono) are embedded in the PDF (their font licences are not yet reviewed, OD-71). `Report.format` still says `docx` although both files are written (OD-72). The console downloads it at `GET /api/runs/{id}/report.pdf` (added in the orchestrator server).

## LLM narrative and judge

`narrative.py` (plan Phase 6 Insight tasks 2 and 3; deck slide 40 stage 3; OD-6; OD-66). Both calls go through `edp_gateway` (ADR-0009); block 8 imports no model client and reads no key.

| Step | What happens |
|---|---|
| Choose | `params["narrative_sections"]`, any of `summary`, `margins`, `envelope`; default `["summary"]`. `params["narrative"] = false` keeps the template for the run |
| Mask | In each chosen section template, every claim placeholder (`{lc0.margin}`) becomes `{c<n>}` and every other token holding a digit (part number, load-case id, grade, `OD-56`, `AC-P5-02`) becomes `{t<n>}`; identifiers are matched as whole tokens, as in the fact check. The model sees no figure from the run |
| Narrate | Gateway role `text`, prompt `b8-narrative-1`, one call for all chosen sections, structured reply `{"sections": [{"key", "text"}]}`. The run's `params["data_class"]` (default `client`, OD-39) goes to the gateway, which redacts client text as it does for every call |
| Validate | Per section, the rewrite is rejected and the template text kept when it holds a digit outside a placeholder, a placeholder the section did not have, a stray brace, a placeholder joined to a letter, digit, another placeholder or sign (`{c1}{c2}`, `-{c1}`, `LC-{c1}`: the printed value would merge into a longer number or an identifier), or drops one of the section's placeholders, or when the section is missing. Each rejection adds an information flag `NARRATIVE_REJECTED` and the reason in `metrics["narrative"]["rejected"]` |
| Injection | The template text is also kept (`NARRATIVE_REJECTED`, reason starting `PROMPT_INJECTION_SUSPECTED` in `metrics["narrative"]["rejected"]`) for a section whose own input matches an injection pattern of the gateway guard (`edp_gateway.guard.screen`, run here on the masked and the unmasked template), for every section of a narrative call on which the gateway raised `PROMPT_INJECTION_SUSPECTED` (one call carries all chosen sections, so the flag is not traced to one), for a rewrite that matches a pattern itself, and for every rewrite when the judge call raised the flag. The gateway's own `PROMPT_INJECTION_SUSPECTED` flags stay on the result (security review finding 2) |
| Fill | Code puts the values back (`{c<n>}` as the claim's printed value, `{t<n>}` as written). The assumptions section says which sections a model rewrote; its fixed closing sentence is swapped as a whole, never by substring |
| Fact check | The deterministic checker runs on the final report as before and stays the blocking gate (AC-P6-03) |
| Judge | Gateway role `judge` (OD-43), prompt `b8-judge-1`: reads each accepted section's masked template beside the masked rewrite and returns `faithful`, `unsupported` (statements the facts do not support, or verdicts lost) and `score` (0 to 1). Stored in `metrics["judge"]`. Advisory only: no threshold (AC-P6-04, TBD-AC-6); a "not faithful" verdict adds the information flag `NARRATIVE_JUDGED_UNFAITHFUL` and the text stays. Not run when no section was accepted or no `judge` model is configured |

Gateway availability: block 8 is loaded by entry point with no arguments, so it creates the gateway on first use from `GatewayConfig.load()` (`.env` and `EDP_*` variables). With no `OPENAI_API_KEY` or no `EDP_LLM_MODEL_TEXT` it keeps the template text and adds no flag; `metrics["narrative"]` is `{"source": "template", "reason": ...}`. A gateway error during the call keeps the template and adds the information flag `NARRATIVE_FAILED`. Tests pass a `Gateway` with a fake backend to `InsightReport(store, gateway=...)`.

Lineage: every model call is listed in `metrics["model_calls"]` as `{"purpose": "narrative" | "judge", "model", "prompt_version", "data_class"}` (read by `edp_catalogue.lineage`); the gateway's usage log holds tokens and cost.

Limits:
- The deterministic check sees printed values only. A rewrite that swaps two placeholders, or reverses a verdict in words ("below one"), passes it; only the judge can catch that, and the judge does not block.
- Number words ("two load cases") are not detected; the prompt forbids new ones.
- DeepEval (plan §7 Reports) is not used: it brings its own model client and telemetry, which ADR-0009 does not allow without review (OD-66).

Not built:
- PPTX;
- the predictive and prescriptive levels (Release 2);
- DeepEval metrics for the judge (OD-66), and thresholds for faithfulness and hallucination (TBD-AC-6);
- report versions per audience;
- locking signed copies;
- plots of the envelope curve (plan §4.2 lists matplotlib / Plotly).

Planned stack (plan §4.2): Jinja2 + docxtpl / python-docx, WeasyPrint or Typst, matplotlib / Plotly, DeepEval.
