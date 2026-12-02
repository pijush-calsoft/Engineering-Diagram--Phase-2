# CLAUDE.md: working harness for this repository

The AI-Powered Engineering Diagram Platform (EDP) monorepo. Read this first in every session.

## Start of every session

1. Read [docs/progress/PROGRESS.md](docs/progress/PROGRESS.md). It shows where the project stands, phase by phase.
2. Read [docs/open-decisions.md](docs/open-decisions.md) before building anything those decisions touch.
3. For the phase you are working on, read that phase in the plan, `engineering-diagram-platform-plan.md` §6.

## Sources of truth

| Source | Role |
|---|---|
| `engineering-diagram-platform-plan.md` (repo root) | **Baseline plan.** Phases, stack, contract, exit criteria |
| `AI_Engineering_Diagram_Platform_2170_0615 (1).pptx` (repo root); text copy in [docs/reference/deck-text.md](docs/reference/deck-text.md) | Reference only |
| [docs/reference/plan-vs-deck.md](docs/reference/plan-vs-deck.md) | Where the two disagree. Follow the plan, and log the difference; never resolve one silently |

The plan, the deck and its text copy are internal reference documents: they are git-ignored and kept only on the local machine (owner decision 2026-11-25). Never commit or publish them; cite them by section or slide.

## Rules

- **Do not invent.** Every value, threshold, tool or licence in code or docs comes from the plan or deck, with a citation (plan §N / deck slide N). If neither gives it, write it as an open item in `docs/open-decisions.md`. Do not pick a default.
- **Source locators everywhere** (plan principle 1). No output item without a `SourceLocator`.
- **Contract first.** Blocks talk only through `edp_contracts` (plan §3). A breaking change needs a new major contract version.
- **Licence policy** (plan §9, [docs/policies/license-policy.md](docs/policies/license-policy.md)). Never import GPL, AGPL, SSPL or BSL code in-process. GPL tools run as separate processes or containers. `python -m edp_ci.license_gate` must pass.
- **Every model call goes through `edp_gateway`** (ADR-0009): no other code imports litellm or openai, or reads the key.
- **Hosted model APIs only** (OD-5, ADR-0005): OpenAI (OD-37), including multimodal for vision and OCR (OD-38, ADR-0007); no local LLM, no fine-tuning. Keys live only in `.env` (git-ignored; template `.env.example`). Never print, commit or paste a key.
- **Client data stays out of the repo** (plan principle 7). No drawings, models or results in git, and no client names in code or docs.
- **No personal names** in docs. Use roles.
- Git commit messages carry no AI attribution (user's global instruction).
- **Before every commit:** run `bash scripts/ci/run_ci.sh` *after the last edit* and check **its own exit code** (never through a pipe such as `| grep`, which hides failures; that let a failing CI through on 2026-11-25), and read `git diff --cached -- '*pyproject.toml' uv.lock requirements*.txt`. Every new dependency must be one you added on purpose. (On 2026-11-25 an unrelated package, `robocrew`, entered the root dependencies outside the planned work, was swept into a commit by `git add -A`, and was removed in `1a2c7a0`.)
- **Test file names must be unique across the repo** (pytest default import mode). Importlib mode is not used: it names test modules after their path, and the top-level `platform/` folder then hides Python's standard `platform` module.

## Updating the docs (required at the end of every phase or work session)

1. Update the phase row and the task checklist in `docs/progress/PROGRESS.md`.
2. Add or append the phase log `docs/progress/phase-N.md`: what was done, files, how it was verified (commands and results), and what is still pending.
3. Add new open questions to `docs/open-decisions.md`; mark decided ones with the owner and date.
4. Add an ADR in `docs/adr/` for any architecture choice.

## Layout (plan Appendix A)

```
contracts/      edp-contracts: plug-in contract v0.1, artifact schemas, JSON Schema exports (contracts/schemas/)
platform/       kit/ (event bus, block service), fabric/, catalogue/ (Phase 1 local adapters, ADR-0008); gateway/ (Model Gateway, ADR-0009; Presidio and benchmark, ADR-0013)
blocks/         b1_parser (DXF, DWG, PDF, STEP, IGES, STL, scans), b2_interpretation (rule-based), b3_knowledge_graph (SQLite adapter), b4_generation (plate and bracket templates), b5_opencad (static check, sandbox, independent checks, STEP), b6_solvers (Gmsh; CalculiX, Code_Aster and FEniCSx connectors chosen by `params["solver"]`; mesh check, convergence study, FMEA input), b7_surrogate (DoE, GP surrogate, failure envelope, MLflow), b8_report (fact-checked DOCX and PDF, LLM narrative and judge, signed copies); floorplan (floor plans: design chat, layout, DXF and 3D model, block `fp_design`; rules `fp_checks`, CalculiX slab check `fp_structure`, signed-off report `fp_report`; DXF reader `fp_read`; ADR-0014, OD-79, OD-81, OD-82); optimiser/ (R2), twin/ (R3) not started
domain_packs/   per-family material cards, load cases, FMEA sheet, block 7 DoE settings (construction; sheet_metal for brackets; residential layout settings for floor plans, illustrative, OD-80; ADR-0010)
orchestrator/   LangGraph graph, stub blocks 1-8, SQLite checkpointer (ADR-0001); console API, audit-trail input, locked signed copies, backup and restore
console/        React + Vite + TS console (Phase 1 shell + chat panel, assistant-ui); served by edp_orchestrator.server
mcp/            edp-mcp: MCP server, one tool per block, stdio only (ADR-0012)
eval/           edp-eval: golden manifests, metrics, synthetic drawing generator incl. construction base plates (plan §7, OD-7, OD-55)
deploy/         Helm, Argo CD, OpenTofu                  (out of POC scope: no containers, OD-21)
docs/           adr/, progress/, reference/, requirements/, policies/, setup/, runbooks/, security/, demo/, open-decisions.md
scripts/ci/     edp-ci: provider-neutral CI steps and licence gate (not in Appendix A; added for Phase 0 task 5)
```

## Commands

Local setup (OD-2, runs locally): `cp .env.example .env`, then fill in `OPENAI_API_KEY` and the other values you have. Install with uv (`uv sync`) or pip (`pip install -r requirements-dev.txt`, run from the repo root).

```bash
uv sync                                   # install the workspace (Python >= 3.11; uv)
uv run pytest                             # all tests
uv run ruff check .                       # lint
uv run mypy contracts/src eval/src scripts/ci/src platform/kit/src platform/fabric/src platform/catalogue/src platform/gateway/src orchestrator/src mcp/src blocks/b1_parser/src blocks/b2_interpretation/src blocks/b3_knowledge_graph/src blocks/b4_generation/src blocks/b5_opencad/src blocks/b6_solvers/src blocks/b7_surrogate/src blocks/b8_report/src
uv run python -m edp_ci.license_gate      # licence policy gate
uv run python -m edp_contracts.export     # regenerate contracts/schemas/*.json
uv run python -m edp_gateway check       # live check of every configured model (synthetic text; never prints the key)
uv run python -m edp_gateway usage       # model spend and tokens from the usage log
uv run python -m edp_gateway benchmark [--out DIR]   # nightly benchmark: 5 synthetic tasks through the gateway (ADR-0013); exit 0 pass, 1 fail, 2 nothing ran (no key)
bash scripts/ci/run_ci.sh                 # everything CI runs
uv export --format requirements.txt --no-dev --no-hashes --frozen -o requirements.txt   # after any dependency change
uv export --format requirements.txt --no-hashes --frozen -o requirements-dev.txt
uv run python -m edp_orchestrator --file eval/golden/data/synthetic/syn-iso-plate-000.dxf --data-dir var [--real-blocks]   # walking skeleton
uv run python -m edp_eval.suites.parser_dxf --golden eval/golden/data/synthetic --value-tol 1e-6 --n-bins 10
uv run python -m edp_eval.suites.interpretation --golden eval/golden/data/synthetic --value-tol 1e-6
uv run python -m edp_eval.synth --out eval/golden/data/families --families 24 --revisions 3 --seed 2026 --uri-prefix s3://edp-fabric/golden/families
uv run python -m edp_eval.suites.knowledge_graph --golden eval/golden/data/families
uv run python -m edp_eval.synth --out eval/golden/data/synthetic-dwg --dwg-from eval/golden/data/synthetic   # needs LibreDWG (setup guide §2)
uv run python -m edp_eval.synth --out eval/golden/data/synthetic-pdf --pdf-from eval/golden/data/synthetic
uv run python -m edp_eval.synth --out eval/golden/data/models --models 20 --seed 2026 --uri-prefix s3://edp-fabric/golden/models
uv run python -m edp_eval.suites.models --golden eval/golden/data/models --value-tol 1e-6
uv run python -m edp_eval.synth --out eval/golden/data/synthetic-scan --scan-from eval/golden/data/synthetic-pdf --dpi 150 --max-skew-deg 2 --seed 2026
uv run python -m edp_eval.suites.parser_scan --golden eval/golden/data/synthetic-scan --value-tol 1e-6 --n-bins 10 --limit 20   # live model calls, about 2 USD
uv run python -m edp_orchestrator.server --data-dir var/console --golden eval/golden/data/synthetic eval/golden/data/models   # console at http://127.0.0.1:8765
(cd console && npm install && npm run build)                                    # build the console UI
(cd console && npm run test:e2e)                                                # console end-to-end tests (Playwright, installed Edge; no model calls)
uv run python -m edp_eval.synth --out eval/golden/data/synthetic --count 80 --seed 2026 --uri-prefix s3://edp-fabric/golden/synthetic
uv run python -m edp_eval.synth --out eval/golden/data/construction --construction 24 --seed 2026 --uri-prefix s3://edp-fabric/golden/construction
uv run python -m edp_eval.synth --out eval/golden/data/floorplans --floorplans 30 --seed 2026 --uri-prefix s3://edp-fabric/golden/floorplans   # floor-plan DXFs in three styles (OD-82)
uv run python -m edp_eval.suites.floorplan_read --golden eval/golden/data/floorplans [--out FILE]   # floor-plan reading accuracy
uv run python -m edp_orchestrator --file eval/golden/data/construction/con-iso-base_plate-003.dxf --data-dir var/con --real-blocks --domain-pack construction --approve-as design-lead   # drawing to signed report; needs CalculiX and Gmsh (setup guide §3a)
# block 6 solver per run: params["solver"] = "calculix" (default), "code_aster" (OD-74) or "fenicsx" (OD-75), set with the CLI `--solver` flag or in the run params (an MCP tool call or `Orchestrator.start`); no console option yet; setup guide §3a
uv run python -m edp_eval.suites.generation --golden eval/golden/data/synthetic --value-tol 1e-6 [--family bracket] [--workers 4]   # Phase 4 exit criteria (blocks 1 to 5)
uv run python -m edp_eval.suites.mesh_convergence --golden eval/golden/data/construction --ids 006 003 000 --variant 003:30 --factors 1.41 1 0.71 0.5 --budget-s 200 --out var/mesh-convergence.json   # block 6 mesh convergence (OD-57); about 800 s, needs CalculiX and Gmsh
uv run python -m edp_mcp --data-dir var/mcp   # MCP tools over stdio, one per block (ADR-0012, OD-69)
# floor plans (OD-79, ADR-0014): in the console, "Design a floor plan" opens the design chat (POST /api/designs/chat; needs OPENAI_API_KEY with account credit); tests: uv run pytest blocks/floorplan/tests orchestrator/tests/test_console_floorplan.py (scripted model, no provider call)
uv run python -m edp_orchestrator.backup backup --data-dir var/console --out backups/console.zip   # also: verify --archive <zip>; restore --archive <zip> --data-dir <new folder> (docs/runbooks/console.md)
```

Regenerate `contracts/schemas/` after any contract change, and commit the result with the change.
