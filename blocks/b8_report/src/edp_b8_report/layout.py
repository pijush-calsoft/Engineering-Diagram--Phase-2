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
# The signed copy's status line (edp_b8_report.signed). Placeholder wording pending OD-40; OD-77.
SIGNED_LEAD = "Signed off by {reviewer} on {date}. "
SIGNED_REST = "Locked copy: its SHA-256 hashes are recorded in the run's sign-off manifest."
CLAIMS_TITLE = "Figures and where they come from"
CLAIMS_HEAD = ("Claim", "Value", "Unit", "Run Store reference")


def signed_status(reviewer: str, date: str) -> tuple[str, str]:
    """The status line (bold lead, rest) of a signed copy. ``reviewer`` is the text the person typed
    when approving (a role, OD-40 open); ``date`` is the UTC date of the approval."""
    return SIGNED_LEAD.format(reviewer=reviewer, date=date), SIGNED_REST


def title(meta: dict[str, Any]) -> str:
    """The document title; another family's report (a floor plan, OD-79) gives its own in
    ``meta["title"]``."""
    if meta.get("title"):
        return str(meta["title"])
    return f"Design insight report: {meta['part']} rev {meta['revision']}"


def section_title(key: str, meta: dict[str, Any]) -> str:
    """A section's heading: ``meta["section_titles"]`` may rename one for another family's report."""
    return str((meta.get("section_titles") or {}).get(key) or TITLES[key])


def meta_rows(report: Report, meta: dict[str, Any]) -> list[tuple[str, str]]:
    if "rows" in meta:  # another family's report lists its own rows between the run and the schema
        rows = [(str(a), str(b)) for a, b in meta["rows"]]
        return [("Run", report.run_id), *rows, ("Report schema", report.schema_version)]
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
