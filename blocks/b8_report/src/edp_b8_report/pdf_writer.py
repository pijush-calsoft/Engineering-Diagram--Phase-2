"""Write a ``Report`` as PDF with Typst (plan Phase 6 Insight task 1: "PDF or DOCX"; plan §4.2 block 8
names "WeasyPrint or Typst"; ADR-0011).

Same content as the DOCX (``layout``): title, draft line, metadata rows, the seven sections and the
claims table. No report text is ever written as Typst markup: every string goes into the source as
a Typst string literal (``typst_str``), so characters such as ``*``, ``#``, ``$``, ``@``, ``<`` or
``[`` in a part number or a load-case id are printed, never interpreted.

Compiling is offline: the source imports no Typst package (no ``@preview``), system fonts are
ignored, and only the fonts inside the typst wheel are used (Libertinus Serif for text, DejaVu Sans
Mono for references). Typst embeds the subset of each font it uses in the PDF. The page size, font
sizes and margins below are layout choices, not engineering values.
"""

from typing import Any

import typst

from edp_b8_report.layout import (
    CLAIMS_HEAD,
    CLAIMS_TITLE,
    DRAFT_LEAD,
    DRAFT_REST,
    claim_rows,
    meta_rows,
    section_title,
    title,
)
from edp_contracts.artifacts.report import Report

FONT = "Libertinus Serif"  # in the typst wheel (typst.Fonts(include_system_fonts=False))
MONO = "DejaVu Sans Mono"  # in the typst wheel

_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def typst_str(text: str) -> str:
    """``text`` as a Typst string literal. Inside a string only ``\\`` and ``"`` are special, so
    markup characters need no escape; other control characters become ``\\u{..}``."""
    out = []
    for ch in text:
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{{{ord(ch):x}}}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _cell(text: str) -> str:
    return f"[#{typst_str(text)}]"


def to_typst(report: Report, meta: dict[str, Any], status_line: tuple[str, str] | None = None) -> str:
    """The Typst source of the report (kept separate from compiling so tests can read it).

    ``status_line`` (bold lead, rest) replaces the draft line and the footer lead (signed copy)."""
    lead, rest = status_line or (DRAFT_LEAD, DRAFT_REST)
    doc_title = title(meta)
    lines = [
        f"#set document(title: {typst_str(doc_title)}, date: none)",
        '#set page(paper: "a4", margin: 2cm, footer: context align(center, text(size: 8pt)['
        f"#{typst_str(f'{lead}Run {report.run_id}, page ')}"
        '#counter(page).display("1 of 1", both: true)]))',
        f'#set text(font: "{FONT}", size: 10.5pt, lang: "en", hyphenate: false)',
        "#set par(justify: false)",
        "#set table(stroke: 0.4pt + gray, inset: 4pt)",
        f'#text(size: 17pt, weight: "bold")[#{typst_str(doc_title)}]',
        "",
        f"#par[#strong[#{typst_str(lead)}]#{typst_str(rest)}]",
        "",
        "#table(columns: (auto, 1fr), "
        + ", ".join(f"{_cell(k)}, {_cell(v)}" for k, v in meta_rows(report, meta))
        + ")",
    ]
    for section in report.sections:
        lines += [
            "",
            f"#heading(level: 1)[#{typst_str(section_title(section.key, meta))}]",
            f"#par[#{typst_str(section.text)}]",
        ]
    rows = [CLAIMS_HEAD, *claim_rows(report)]
    lines += [
        "",
        f"#heading(level: 1)[#{typst_str(CLAIMS_TITLE)}]",
        "#text(size: 8pt)[#table(columns: (auto, auto, auto, 1fr), "
        + ", ".join(
            ", ".join([_cell(c), _cell(v), _cell(u), f'[#text(font: "{MONO}")[#{typst_str(r)}]]'])
            for c, v, u, r in rows
        )
        + ")]",
        "",
    ]
    return "\n".join(lines)


def to_pdf(report: Report, meta: dict[str, Any], status_line: tuple[str, str] | None = None) -> bytes:
    compiler = typst.Compiler(ignore_system_fonts=True)
    pdf = compiler.compile(input=to_typst(report, meta, status_line).encode("utf-8"), format="pdf")
    if not isinstance(pdf, bytes):  # a single PDF, never pages (pages are PNG/SVG only)
        raise RuntimeError("Typst did not return one PDF document")
    return pdf
