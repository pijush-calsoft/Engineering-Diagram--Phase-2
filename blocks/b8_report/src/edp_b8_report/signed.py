"""The signed copy of a report (deck slide 77 "Signed copies are locked"; OD-61, OD-77).

Block 8 writes the draft DOCX and PDF and stops for sign-off. When a person approves that stop, the
orchestrator (``edp_orchestrator.signoff``) renders the signed copy once with ``render_signed``:
the same report and the same document metadata the draft was written from, with the draft line
replaced by "Signed off by <reviewer> on <date>". ``reviewer`` is the text the person typed when
approving (a role; no names are kept in code). The wording is a placeholder pending OD-40.

Block 8 keeps the document metadata it wrote the draft with in ``metrics["document_meta"]``, so
the signed copy shows the same title and metadata rows as the draft the reviewer read.
"""

from typing import Any

from edp_b8_report.docx_writer import to_docx
from edp_b8_report.layout import signed_status
from edp_b8_report.pdf_writer import to_pdf
from edp_contracts.artifacts.report import Report

__all__ = ["render_signed", "signed_status"]


def render_signed(report: Report, meta: dict[str, Any], reviewer: str, date: str) -> tuple[bytes, bytes]:
    """(DOCX, PDF) of the signed copy. ``date`` is the approval date (UTC, ``YYYY-MM-DD``)."""
    reviewer = " ".join(reviewer.split())
    if not reviewer:
        raise ValueError("a signed copy needs the reviewer text the person typed")
    line = signed_status(reviewer, date)
    return to_docx(report, meta, line), to_pdf(report, meta, line)
