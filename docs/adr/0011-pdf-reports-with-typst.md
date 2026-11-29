# ADR-0011: PDF reports with Typst

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-27 |
| Phase | Phase 6 (block 8, Insight and report) |

## Context

Block 8's report is "PDF or DOCX" with sections summary, inputs, model, margins, envelope, flags and assumptions (plan Phase 6 Insight task 1; plan §2.1 B8 to O4; [acceptance-criteria.md](../requirements/acceptance-criteria.md) §7). The DOCX was built first, with python-docx (plan §4.2 block 8: "Jinja2 + docxtpl / python-docx"). For PDF, plan §4.2 names "WeasyPrint or Typst". The deck places export in the report pipeline's last stage, "Review and Export" (deck slide 40).

Constraints from the repo: the POC runs locally on Windows without containers (OD-2, OD-21); dependencies must pass the licence gate (plan §9, [license-policy.md](../policies/license-policy.md)); a report must be written only after the fact check passes (AC-P6-03); and report text must never be interpreted as markup, because part numbers, ids and block 7's method names are printed verbatim.

## Options considered

| Option | Source | Notes |
|---|---|---|
| A. Typst, through the `typst` Python package (Apache-2.0) | plan §4.2 | One wheel with the Typst compiler and its fonts (Libertinus Serif, New Computer Modern, DejaVu Sans Mono); no native libraries to install. Compiles in-process from a string; offline unless the source imports a package from the network (`@preview`) |
| B. WeasyPrint (BSD-3-Clause) from HTML | plan §4.2 | Needs the Pango and GTK native libraries; on Windows these come from a separate installer (MSYS2 or GTK runtime), outside uv |
| C. Convert the DOCX to PDF (LibreOffice headless) | none | A large separate install; not named in plan §4.2 |

## Decision

Proposed: **Option A**.

- `edp_b8_report.pdf_writer` builds a Typst source from the same layout as the DOCX (`edp_b8_report.layout`: title, "DRAFT: not signed off" line, metadata rows including "Changed from the drawing", the seven sections, the claims table with Run Store references) and compiles it with `typst.Compiler(ignore_system_fonts=True)`.
- No report text is written as markup: every string enters the source as a Typst string literal, where only `\` and `"` are escaped.
- No Typst packages are imported, so compiling needs no network. System fonts are ignored, so the output does not depend on the machine; Typst embeds the font subsets it uses.
- The PDF is written only when the fact check passes, next to the DOCX; artifact kind `pdf`.

## Consequences

- One more dependency, `typst` (Apache-2.0), already in the workspace lock; no native install step. The licence gate passes with it (2026-11-27). The wheel's CycloneDX SBOM (dist-info/sboms) lists its Rust crates as MIT, Apache-2.0, BSD-2/3-Clause, Zlib, Unicode-3.0, 0BSD, CC0-1.0 and one MPL-2.0 crate (`option-ext`), all allowed by plan §9; no GPL. The fonts the PDF embeds come from the `typst-assets` crate; their own font licences were not reviewed for this ADR (open item below).
- The layout is code, not a template file. Report templates as part of each domain pack (deck slide 40) are not built for either format.
- Layout values (A4, 2 cm margins, font sizes) are presentation choices, not engineering values.
- The PDF is not PDF/A. Whether signed copies must be PDF/A is part of locking signed copies (deck slide 77), not built (OD-61).

## Open items

- Sign-off wording and locking signed copies: OD-40, OD-61.
- Report templates per domain pack and audience (deck slides 40, 59): OD-29.
- Licences of the fonts embedded in each PDF (Libertinus Serif, DejaVu Sans Mono from `typst-assets`): to be reviewed and recorded in the licence policy before reports leave the team (OD-71).
- `Report.format` holds one value, while block 8 writes both DOCX and PDF (OD-72).

## Sources

- Plan §2.1, §4.2, §9, Phase 6 Insight task 1, as recorded in [acceptance-criteria.md](../requirements/acceptance-criteria.md) §7.
- Deck slides 40, 59, 77.
- [open-decisions.md](../open-decisions.md): OD-2, OD-21, OD-29, OD-40, OD-61, OD-71, OD-72.
