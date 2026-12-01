# Block 4: Generation

**Status: template path built for plates and sheet-metal brackets (2026-11-26).** The LLM path is not started. Package `edp_b4_generation`.

Turns a design graph into an editable CadQuery script whose parameters trace back to the drawing; template first, LLM second (plan Phase 4; deck slide 47 template zoo). Output: `cad_script` artifact.

| Built | Where |
|---|---|
| `plate` template: plates with through holes and one optional centred slot. Covers the generic `plate` family and the construction `base_plate` family | `edp_b4_generation.templates` (`plan_plate`, `render_plate`) |
| `bracket` template: sheet-metal L-brackets, one bend (inner radius and sheet thickness from the bend feature), through holes in the horizontal flange (OD-12, OD-68) | `plan_bracket`, `render_bracket` |
| Template choice from the part's shape (a bend means a bracket), limited to the templates the run's domain pack supports: `construction` has `plate`, `sheet_metal` has `bracket` ([ADR-0010](../../docs/adr/0010-domain-packs-and-pass-through.md), OD-68) | `template_for`, `plan_for`, `TEMPLATES_BY_PACK` |
| A named-parameter block at the top of every script; each parameter carries the source locator of its design-graph node (Phase 4 exit: 100 % parameters with locators) | both templates |
| `NO_TEMPLATE` flag for a person when no allowed template fits: a bracket in the construction pack, a plate in the sheet-metal pack, several slots or bends, missing outline size, an ambiguous flange height, a hole off the flat of the flange | `Generation.run` |
| Pass-through when the run names no domain pack (ADR-0010) | `edp_kit.passthrough` |

Bracket parameters and where each comes from on the drawing:

| Parameter | Meaning | Design-graph node (block 2) |
|---|---|---|
| `flange_a` | outer height of the upright flange | the one part-level linear dimension left after the outline and the bend thickness (block 2 gives it no `role`) |
| `flange_b` | outer length of the horizontal flange | part-level dimension with `role` length |
| `width` | width of both flanges | part-level dimension with `role` width |
| `thickness` | sheet thickness | `bend1.thickness` |
| `bend_radius` | inner bend radius | `bend1.radius` |
| `holeN_x`, `holeN_y`, `holeN_diameter` | holes in the horizontal flange, from the outer back face | `holeN.*` |

The plate template needs the plate's outline size; block 2 names the part-level dimensions that measure it (`role`: length, width, thickness). For a bracket, block 2 names only length and width; the flange height is found by elimination, and more than one candidate stops the template rather than guessing.

Measured with `python -m edp_eval.suites.generation` (Phase 4 exit criteria): see [phase-4.md](../../docs/progress/phase-4.md).

Not built:
- OpenSCAD output;
- the LLM path through the Model Gateway, with its repair loop (plan Phase 4 tasks 2 and 3);
- brackets with more than one bend, holes in the upright flange, or slots; other sheet-metal shapes;
- the benchmark harness (deck F-22).

Planned stack (plan §4.2): CadQuery or build123d, OpenSCAD CLI. Code model through the Model Gateway (ADR-0005 replaces the plan's self-hosted Qwen-Coder).
