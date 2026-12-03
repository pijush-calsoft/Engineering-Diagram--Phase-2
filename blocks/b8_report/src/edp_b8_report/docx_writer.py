"""Write a ``Report`` as DOCX (plan Phase 6 Insight task 1: "PDF or DOCX"; deck slide 40).

Sections follow the contract's template keys (summary, inputs, model, margins, envelope, flags,
assumptions). The document only lays out text the report already holds; it adds no numbers.
python-docx is MIT (plan §4.2 block 8 lists docxtpl / python-docx). The PDF is ``pdf_writer``;
both take their content from ``layout``.
"""

import io
from typing import Any

from docx import Document

from edp_b8_report.layout import (
    CLAIMS_HEAD,
    CLAIMS_TITLE,
    DRAFT_LEAD,
    DRAFT_REST,
    TITLES,
    claim_rows,
    meta_rows,
    section_title,
    title,
)
from edp_contracts.artifacts.report import Report

__all__ = ["TITLES", "to_docx"]


def to_docx(report: Report, meta: dict[str, Any], status_line: tuple[str, str] | None = None) -> bytes:
    """The report as DOCX. ``status_line`` (bold lead, rest) replaces the draft line; the signed copy
    passes ``layout.signed_status`` (``edp_b8_report.signed``)."""
    lead, rest = status_line or (DRAFT_LEAD, DRAFT_REST)
    doc = Document()
    doc.add_heading(title(meta), level=0)
    status = doc.add_paragraph()
    status.add_run(lead).bold = True
    status.add_run(rest)
    table = doc.add_table(rows=0, cols=2)
    for label, value in meta_rows(report, meta):
        row = table.add_row().cells
        row[0].text, row[1].text = label, value
    for section in report.sections:
        doc.add_heading(section_title(section.key, meta), level=1)
        doc.add_paragraph(section.text)
    doc.add_heading(CLAIMS_TITLE, level=1)
    claims = doc.add_table(rows=1, cols=4)
    for cell, text in zip(claims.rows[0].cells, CLAIMS_HEAD, strict=True):
        cell.text = text
    for values in claim_rows(report):
        for cell, text in zip(claims.add_row().cells, values, strict=True):
            cell.text = text
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
