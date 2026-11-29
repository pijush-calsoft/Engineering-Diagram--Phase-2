# Domain pack: sheet_metal

A domain pack carries what is specific to one component family (deck slide 34 and its notes; ADR-0010). This one is for sheet-metal L-brackets, one of the two R1 part families the plan recommends ("prismatic machined parts and sheet-metal brackets", plan Phase 0 task 3; OD-12). It was added so a bracket run has a pack of its own instead of borrowing the construction pack (OD-68).

| File | What it holds | Source of the values | Status |
|---|---|---|---|
| `materials.json` | S235JR: E, nu, minimum yield by thickness, gamma_M0. The other grades the synthetic bracket drawings name (1.4301, EN AW-5754, ASTM A36, AL 6061-T6, AISI 304) are listed with no values | S235JR: EN 10025-2; EN 1993-1-1 sections 3.2.6 and 6.1 (as the construction pack) | Standard values for S235JR only; the rest open (OD-68) |
| `load_cases.json` | No load cases (an empty list) | None | Open (OD-68) |

Templates: block 4 uses the `bracket` template for this pack and nothing else (`edp_b4_generation.templates.TEMPLATES_BY_PACK`). A flat plate run with this pack is flagged `NO_TEMPLATE`.

Used by:

- Block 4 (`edp_b4_generation`): the `bracket` template (one bend, through holes in the horizontal flange).
- Block 5 (`edp_b5_opencad`): validity, bounding box, sheet thickness, bend radii and hole probes.
- Block 6 (`edp_b6_solvers`): no load case applies to `bracket`, so the run passes through with an `info` flag (ADR-0010). Blocks 7 and 8 then pass through too.

Not yet in the pack: load cases, material values for grades other than S235JR, glossary, drawing templates beyond the synthetic generator, prompt library, design checks (for example minimum bend radius or hole-to-bend distance) and report templates.
