# Domain pack: construction

A domain pack carries what is specific to one component family: glossary, drawing templates, validation rules (load cases, standards, checks), prompt library, benchmark golden set, optional domain model and report templates (deck slide 34 and its notes; deck slide 40 Template Registry). This one is for construction steelwork, starting with column base plates (owner direction 2026-11-26).

| File | What it holds | Source of the values | Status |
|---|---|---|---|
| `materials.json` | Steel grades S275JR, S355JR, S355J2: E, nu, minimum yield by thickness, gamma_M0 | EN 10025-2; EN 1993-1-1 sections 3.2.6 and 6.1 | Standard values |
| `load_cases.json` | One uplift case for a base plate under an HEA 200 column | Footprint from EN 10365 nominal sizes; the 100 kN load is **illustrative only** | Replace with project loads (OD-56) |
| `fmea.csv` | Two failure modes of the base plate under the uplift case, each linked to a load case and a check quantity (stress: checked by block 6's margin; displacement: no margin, so reported as not checked). Parsed by `edp_b6_solvers.fmea` | None: written for the pack's own load case; severity, occurrence, detection and RPN are left empty | **Illustrative only** (`illustrative` column); format and ownership open (OD-76) |
| `doe.json` | Block 7 settings: thickness range (0.8 to 2.0 times the run's thickness, clipped to the material's thickest yield band), 6 training and 3 hold-out points, seed, spot checks, curve points, sensitivity load range, solver concurrency | None: neither the plan nor the deck gives them | **Starting values, not plan values** (OD-65) |

Used by:

- `edp_eval.synth.construction`: base-plate golden drawings (detailing rules from EN 1090-2 and EN 1993-1-8).
- Block 6 (`edp_b6_solvers`): material card and load cases for the CalculiX run; every margin links to the load-case row here by file hash and case id (plan Phase 5 exit criterion).
- Block 7 (`edp_b7_surrogate`): the DoE settings in `doe.json`, and the same material card (the allowable follows the yield band at each thickness) and load-case rows; every envelope links to its load-case row. A pack without `doe.json` makes block 7 pass the run through.
- Block 8 (`edp_b8_report`): the report states the pack, its hash and whether any load case is illustrative.

Not yet in the pack: glossary, drawing templates beyond the synthetic generator, prompt library, design-code checks such as bolt bearing and anchor tension, and fin plates or angle cleats.
