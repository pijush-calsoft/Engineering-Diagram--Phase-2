"""Run Store and fact checker for block 8 (plan Phase 6 Insight tasks 2 and 3; deck slide 40).

Run Store: the run's stored artifacts as JSON documents, keyed by artifact kind. A claim's
``run_store_ref`` is ``<kind>:<JSON pointer>``, for example
``solver_runs:/runs/0/max_von_mises_MPa``.

The checker blocks a report (plan Phase 6 Insight task 3; deck slide 40 "a mismatch blocks
release") when:

1. a claim's reference does not resolve, or resolves to a different value;
2. a section cites a claim id the report does not hold (``Report.unresolved_claim_ids``);
3. a number appears in a section's text that is not the printed form of a claim that section
   cites (AC-P6-02: every number comes from the Run Store, never typed). Identifiers such as
   part numbers and load-case ids are not read as numbers.

How identifiers are left out: numbers are read from the section text as written, never from a text
with identifiers cut out, so leaving out an identifier cannot create or change a number (cutting a
one-letter revision "C" out of "TBD-AC-5" used to leave "-5"). An identifier counts only where it
stands as a whole token (``identifier_spans``), and a number is skipped only when one such identifier
occurrence holds the whole number, as "200" in the column section "HEA 200".
"""

import math
import re
from typing import Any

from edp_contracts.artifacts.report import NumericClaim, Report

NUMBER = re.compile(r"(?<![A-Za-z0-9_.-])-?\d+(?:[.,]\d+)?(?![A-Za-z0-9_])")
# Characters that join an identifier to its neighbour: an identifier is a whole token only when neither
# neighbour is one of them.
WORD = "A-Za-z0-9_"


def identifier_pattern(identifiers: list[str]) -> re.Pattern[str] | None:
    """Any of ``identifiers`` as a whole token, longest first; None when there are none.

    Used to find identifiers in the fact check and to mask them for the narrative, so that an identifier
    is never matched inside a longer token: "C" is not found in "TBD-AC-5" or "C3D10", "LC-1" not in
    "LC-12"."""
    idents = sorted({i for i in identifiers if i.strip()}, key=lambda i: (-len(i), i))
    if not idents:
        return None
    return re.compile(f"(?<![{WORD}])(?:{'|'.join(re.escape(i) for i in idents)})(?![{WORD}])")


def identifier_spans(text: str, identifiers: list[str]) -> list[tuple[int, int]]:
    """Where identifiers stand in ``text``: at each position, the longest identifier that starts there
    as a whole token. Occurrences may overlap."""
    pattern = identifier_pattern(identifiers)
    if pattern is None:
        return []
    # A zero-width search at every position, so an occurrence that overlaps another is found too.
    starts = re.compile(f"(?=({pattern.pattern}))")
    return [(m.start(), m.start() + len(m.group(1))) for m in starts.finditer(text)]


def numbers(text: str, identifiers: list[str]) -> list[str]:
    """The numbers in ``text`` that the fact check must find among the cited claims: every number as
    written, less those that lie wholly inside an identifier occurrence."""
    spans = identifier_spans(text, identifiers)
    return [
        m.group() for m in NUMBER.finditer(text) if not any(a <= m.start() and m.end() <= b for a, b in spans)
    ]


class RunStore:
    def __init__(self, documents: dict[str, Any]) -> None:
        self.documents = documents

    def resolve(self, ref: str) -> Any:
        kind, _, pointer = ref.partition(":")
        if kind not in self.documents:
            raise KeyError(f"no {kind!r} document in the Run Store")
        node: Any = self.documents[kind]
        for raw in [p for p in pointer.split("/") if p]:
            part = raw.replace("~1", "/").replace("~0", "~")
            node = node[int(part)] if isinstance(node, list) else node[part]
        return node


def fmt(value: float) -> str:
    """How a claim is printed: three significant figures, no exponent."""
    if value == 0:
        return "0"
    digits = max(0, 2 - int(math.floor(math.log10(abs(value)))))
    text = f"{value:.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def check(report: Report, store: RunStore, identifiers: list[str]) -> list[str]:
    problems: list[str] = []
    claims = {c.id: c for c in report.claims}
    for c in report.claims:
        try:
            stored = float(store.resolve(c.run_store_ref))
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            problems.append(f"{c.id}: reference {c.run_store_ref} does not resolve ({exc})")
            continue
        if not math.isclose(stored, c.value, rel_tol=1e-9, abs_tol=1e-12):
            problems.append(f"{c.id}: report says {c.value}, Run Store holds {stored}")
    for cid in sorted(report.unresolved_claim_ids()):
        problems.append(f"section cites unknown claim {cid}")
    for s in report.sections:
        allowed = {fmt(claims[cid].value) for cid in s.claim_ids if cid in claims}
        text = s.text
        if "{" in text or "}" in text:
            problems.append(f"section {s.key}: unfilled placeholder in the text")
        for number in numbers(text, identifiers):
            if number.replace(",", ".") not in allowed:
                problems.append(f"section {s.key}: number {number} is not a cited Run Store value")
    return problems


def claim(cid: str, ref: str, store: RunStore, unit: str | None) -> NumericClaim:
    return NumericClaim(id=cid, value=float(store.resolve(ref)), unit=unit, run_store_ref=ref)
