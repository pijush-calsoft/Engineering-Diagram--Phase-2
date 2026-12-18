"""The floor-plan report (floor-plan phase B; OD-79): the plan, its rule checks and slab checks.

Written with block 8's parts, so it follows the same rules as the base-plate report (plan Phase 6
Insight tasks 2 and 3; deck slide 40): every number in the text is a claim read from the Run Store (the
run's ``floor_plan``, ``plan_checks`` and ``slab_checks`` documents) by code, printed with block 8's
``fmt``, and the fact checker refuses the report if any number does not trace. Room and level names,
the design's assumptions and standard references are identifiers, so their digits are not read as
numbers. The DOCX and PDF come from block 8's writers, with this report's title, rows and section names.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from edp_b8_report.factcheck import RunStore, check, claim, fmt
from edp_contracts.artifacts.report import NumericClaim, Report, ReportSection, SectionKey

SECTION_TITLES = {
    "inputs": "Brief and settings",
    "model": "Rooms",
    "margins": "Checks",
    "flags": "To review",
}
STANDARDS = ["EN 1990", "EN 1991-1-1", "EN 1992-1-1", "OD-79", "OD-80", "OD-81"]


@dataclass
class _Builder:
    store: RunStore
    claims: list[NumericClaim] = field(default_factory=list)
    cited: list[str] = field(default_factory=list)

    def n(self, ref: str, unit: str | None = None) -> str:
        """The printed value at ``ref``, recorded as a claim the current section cites."""
        c = claim(f"C{len(self.claims) + 1}", ref, self.store, unit)
        self.claims.append(c)
        self.cited.append(c.id)
        return fmt(c.value)

    def section(self, key: SectionKey, text: str) -> ReportSection:
        s = ReportSection(key=key, text=text, claim_ids=self.cited)
        self.cited = []
        return s


@dataclass
class Composed:
    report: Report
    identifiers: list[str]
    problems: list[str]


def compose(
    run_id: str,
    plan: dict[str, Any],
    checks: dict[str, Any],
    slabs: dict[str, Any],
    brief: dict[str, Any] | None,
) -> Composed:
    store = RunStore({"floor_plan": plan, "plan_checks": checks, "slab_checks": slabs})
    b = _Builder(store)
    levels = {lv["index"]: lv["name"] for lv in plan["levels"]}
    rooms = plan["rooms"]
    assumptions = list((brief or {}).get("assumptions") or [])
    identifiers = [plan["name"], *levels.values(), *(r["name"] for r in rooms), *assumptions, *STANDARDS]
    material = str((slabs.get("material") or {}).get("name") or "")
    if material:
        identifiers.append(material)  # a grade such as C25/30 is a name, not two numbers
    sections: list[ReportSection] = []

    # Summary
    panels = slabs["panels"]
    worst = min(range(len(panels)), key=lambda i: panels[i]["margin"]) if panels else None
    text = (
        f"{plan['name']}: gross floor area {b.n('plan_checks:/quantities/total_gross_area_m2', 'm2')} m², "
        f"net room area {b.n('plan_checks:/quantities/total_net_area_m2', 'm2')} m². "
        f"Room and layout checks: {b.n('plan_checks:/failed')} fail and {b.n('plan_checks:/passed')} pass."
    )
    if worst is not None:
        p = panels[worst]
        text += (
            f" The smallest slab deflection margin is {b.n(f'slab_checks:/panels/{worst}/margin')}, "
            f"over {p['room_name']}."
        )
    text += " This is a first check on illustrative settings, not a design (OD-80, OD-81)."
    sections.append(b.section("summary", text))

    # Brief and settings
    text = (
        f"Footprint {b.n('floor_plan:/footprint/0', 'mm')} by {b.n('floor_plan:/footprint/1', 'mm')} mm, "
        f"storey height {b.n('floor_plan:/levels/0/height', 'mm')} mm. Wall, door, window and storey "
        f"sizes, the room rules and the slab settings come from the {checks['pack']} domain pack and are "
        "illustrative: no building code has been chosen (OD-80). "
        f"Concrete {slabs['material'].get('name') or 'as set in the pack'}, "
        f"modulus {b.n('slab_checks:/material/E_MPa', 'MPa')} MPa."
    )
    sections.append(b.section("inputs", text))

    # Rooms
    parts = []
    for i, r in enumerate(rooms):
        parts.append(
            f"{r['name']} ({levels.get(r['level'], '')}): {b.n(f'floor_plan:/rooms/{i}/area_m2', 'm2')} m²"
        )
    sections.append(b.section("model", "; ".join(parts) + "."))

    # Checks
    lines = []
    failed = [(i, r) for i, r in enumerate(checks["results"]) if not r["passed"]]
    for i, r in failed:
        if r.get("value") is not None and r.get("limit") is not None:
            unit = {"m2": " m²", "m": " m", "mm": " mm"}.get(r.get("unit") or "", "")
            lines.append(
                f"Fails, {r['title']}: {_name(r['element'], rooms, levels)} has "
                f"{b.n(f'plan_checks:/results/{i}/value', r.get('unit'))}{unit} against "
                f"{b.n(f'plan_checks:/results/{i}/limit', r.get('unit'))}{unit}."
            )
        else:
            lines.append(f"Fails, {r['title']}: {_name(r['element'], rooms, levels)}.")
    if not failed:
        lines.append("Every room and layout check passes.")
    for i, p in enumerate(panels):
        lines.append(
            f"Slab over {p['room_name']} ({levels.get(p['level'] - 1, '')}): deflection "
            f"{b.n(f'slab_checks:/panels/{i}/deflection_mm', 'mm')} mm against a limit of "
            f"{b.n(f'slab_checks:/panels/{i}/limit_mm', 'mm')} mm, "
            f"margin {b.n(f'slab_checks:/panels/{i}/margin')}; "
            f"thin-plate solution {b.n(f'slab_checks:/panels/{i}/navier_mm', 'mm')} mm."
        )
    for note in slabs.get("skipped") or []:
        lines.append(f"Not checked: {_skipped_note(note, levels)}")
    sections.append(b.section("margins", " ".join(lines)))

    # To review
    review = []
    if failed:
        review.append("The failing checks above need a person's decision before the plan is used.")
    if any(p["margin"] < 1 for p in panels):
        review.append("At least one slab panel deflects more than its limit.")
    if any(p["method"] == "navier" for p in panels):
        review.append("CalculiX was not available, so slab deflections are the thin-plate solution only.")
    review.append("Settings and rules are illustrative (OD-80); slab loads are not project loads (OD-81).")
    sections.append(b.section("flags", " ".join(review)))

    # Assumptions and limits
    text = ""
    if assumptions:
        text += "Assumed by the design chat, not given by the person: " + "; ".join(assumptions) + ". "
    text += (
        "Slab panels are linear elastic, uncracked, simply supported on every edge, with no creep, "
        "shrinkage or reinforcement, and no opening over a stair: real long-term deflection is larger. "
        "Loads are characteristic, all at factor one (EN 1990). "
        + (
            "Rooms open off the corridor or, where the brief says, through another room; a footprint is a "
            "rectangle with at most two corners left out (OD-79, OD-93). An L-shaped room's slab panel is "
            "checked as the rectangle round it, which overstates its span."
            if plan.get("brief_uri")
            else "The plan was read from a drawing (OD-82): heights are not on a plan and come from the "
            "pack, rooms that share an open space are split between their names so their areas are "
            "approximate, and "
            "an open-plan room's slab panel is its whole outline box, which overstates its span."
        )
    )
    sections.append(b.section("assumptions", text))

    report = Report(run_id=run_id, format="docx", sections=sections, claims=b.claims)
    return Composed(report=report, identifiers=identifiers, problems=check(report, store, identifiers))


def _name(element: str, rooms: list[dict[str, Any]], levels: dict[int, str]) -> str:
    for r in rooms:
        if r["id"] == element:
            return str(r["name"])
    if element.startswith("L") and element[1:].isdigit():
        return levels.get(int(element[1:]), element)
    return "the plan" if element == "plan" else "an opening"


_SKIPPED = re.compile(r"^(?P<room>.+) \(level (?P<level>\d+)\): (?P<type>.+) panels are not checked$")


def _skipped_note(note: str, levels: dict[int, str]) -> str:
    """A skipped-room note (``edp_floorplan.structure``) with its level by name: level names are
    identifiers for the fact check, a bare level number would not be."""
    m = _SKIPPED.match(note)
    if m is None or int(m["level"]) not in levels:
        return note.split(" (level", 1)[0] + " (its panel type is not checked)."
    return f"{m['room']} ({levels[int(m['level'])]}): {m['type']} panels are not checked."
