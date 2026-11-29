"""What every report document shows, whatever its format (DOCX, PDF): the title, the draft line, the
metadata rows, the section titles and the claims table. The writers only lay this out; they add no
numbers of their own (plan Phase 6 Insight task 2; deck slide 40).
"""

from typing import Any

from edp_contracts.artifacts.report import Report

TITLES = {
    "summary": "Summary",
    "inputs": "Inputs",
    "model": "Model",
    "margins": "Margins",
    "envelope": "Failure envelope",
    "flags": "Flags",
    "assumptions": "Assumptions and limits",
}

DRAFT_LEAD = "DRAFT: not signed off. "
DRAFT_REST = "An engineer must review and sign this report before it is used."
CLAIMS_TITLE = "Figures and where they come from"
CLAIMS_HEAD = ("Claim", "Value", "Unit", "Run Store reference")


def title(meta: dict[str, Any]) -> str:
    return f"Design insight report: {meta['part']} rev {meta['revision']}"


def meta_rows(report: Report, meta: dict[str, Any]) -> list[tuple[str, str]]:
    changed = ", ".join(f"{k} {v:g} mm" for k, v in sorted((meta.get("overrides") or {}).items()))
    return [
        ("Run", report.run_id),
        ("Domain pack", meta["domain_pack"]),
        ("Materials file", meta["materials_sha256"][:16]),
        ("Load cases file", meta["load_cases_sha256"][:16]),
        ("Report schema", report.schema_version),
        ("Changed from the drawing", changed or "nothing"),
    ]


def claim_rows(report: Report) -> list[tuple[str, str, str, str]]:
    return [(c.id, repr(c.value), c.unit or "", c.run_store_ref) for c in report.claims]
