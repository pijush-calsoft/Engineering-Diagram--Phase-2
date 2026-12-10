"""Compose the descriptive and diagnostic insight report (plan Phase 6 Insight tasks 1 and 2;
deck slide 56, levels "Descriptive: what happened" and "Diagnostic: why", Release 1).

The envelope section and its summary sentence come from block 7's ``envelope`` artifact
(``envelope.compose_envelope``). Text comes from fixed templates. Every number is inserted by code
from a claim, and every claim points into the Run Store (``factcheck.RunStore``). The templates, with
their claim placeholders still in place, are kept (``Composed.templates``) so that the narrative
writer (``narrative``; deck slide 40 stage 3) can have a model rewrite them without ever typing a
number.
"""

import math
import re
from dataclasses import dataclass, field
from typing import Any

from edp_b8_report.envelope import NOT_BUILT, compose_envelope
from edp_b8_report.factcheck import RunStore, claim, fmt
from edp_contracts.artifacts.report import NumericClaim, Report, ReportSection, SectionKey

PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")


@dataclass
class Builder:
    store: RunStore
    claims: dict[str, NumericClaim] = field(default_factory=dict)
    identifiers: list[str] = field(default_factory=list)
    sections: list[ReportSection] = field(default_factory=list)
    templates: dict[str, str] = field(default_factory=dict)  # section key -> template with placeholders

    def add(self, cid: str, ref: str, unit: str | None = None) -> None:
        self.claims[cid] = claim(cid, ref, self.store, unit)

    def ident(self, *values: object) -> None:
        self.identifiers.extend(str(v) for v in values if v is not None and str(v))

    def section(self, key: SectionKey, template: str) -> None:
        cited: list[str] = []

        def put(m: re.Match[str]) -> str:
            cid = m.group(1)
            cited.append(cid)
            return fmt(self.claims[cid].value)

        text = PLACEHOLDER.sub(put, template)
        self.templates[key] = template
        self.sections.append(ReportSection(key=key, text=text, claim_ids=sorted(set(cited))))


TEMPLATE_NOTE = "The report text comes from a fixed template; no language model wrote it."


@dataclass
class Composed:
    report: Report
    identifiers: list[str]  # text the fact checker must not read numbers from
    summary: dict[str, Any]  # what the document writers show beside the sections
    templates: dict[str, str]  # section key -> template, claim placeholders such as {lc0.margin} intact


def _pointer(nodes: list[dict[str, Any]], node_id: str) -> int:
    return next(i for i, n in enumerate(nodes) if n["id"] == node_id)


def compose(
    run_id: str, store: RunStore, envelope_absent: str = NOT_BUILT
) -> tuple[Report, list[str], dict[str, Any]]:
    """The report, the identifiers the fact checker must ignore, and a summary for the document.

    ``envelope_absent`` is the envelope section's text when the Run Store holds no ``envelope``."""
    c = compose_parts(run_id, store, envelope_absent)
    return c.report, c.identifiers, c.summary


def compose_parts(run_id: str, store: RunStore, envelope_absent: str = NOT_BUILT) -> Composed:
    """``compose``, plus the section templates the narrative writer starts from."""
    b = Builder(store)
    graph = store.documents["design_graph"]
    nodes = graph["nodes"]
    runs = store.documents["solver_runs"]
    title = store.documents.get("title_block", {})
    part = (title.get("part_number") or {}).get("value") or "unidentified part"
    revision = (title.get("revision") or {}).get("value") or "-"
    b.ident(part, revision)

    # Values a person changed for this run (edp_kit.overrides) are cited from the run's parameters;
    # the drawing's value is cited beside them, so the report never presents a change as read.
    changed = sorted((store.documents.get("run_params") or {}).get("overrides") or {})
    for role in ("length", "width", "thickness"):
        i = next(i for i, n in enumerate(nodes) if n["attributes"].get("role") == role)
        drawing_ref = f"design_graph:/nodes/{i}/attributes/value_mm"
        if role in changed:
            b.add(f"plate.{role}", f"run_params:/overrides/{role}", "mm")
            b.add(f"drawing.{role}", drawing_ref, "mm")
        else:
            b.add(f"plate.{role}", drawing_ref, "mm")
    # Readings a person corrected at the reading review (edp_kit.readings): cite both values.
    corrections: list[tuple[str, str, str]] = []  # (node id, claim key, reviewer)
    for i, n in enumerate(nodes):
        a = n["attributes"]
        if n["kind"] != "parameter" or "corrected_from" not in a or a.get("corrected_from_mm") is None:
            continue
        key = f"corr{len(corrections)}"
        b.add(f"{key}.to", f"design_graph:/nodes/{i}/attributes/value_mm", "mm")
        b.add(f"{key}.from", f"design_graph:/nodes/{i}/attributes/corrected_from_mm", "mm")
        b.ident(n["id"], a.get("corrected_by") or "")
        corrections.append((n["id"], key, a.get("corrected_by") or "a reviewer"))
    # Features a person added, removed or changed at the reading review (edp_kit.readings).
    feature_changes: list[str] = []
    for n in nodes:
        a = n["attributes"]
        if n["kind"] != "feature":
            continue
        if a.get("removed") and not a.get("retyped_to"):
            by = a.get("removed_by") or "a reviewer"
            feature_changes.append(f"{n['id']} removed by {by}")
        elif a.get("retyped_from") or a.get("added_by"):
            by = a.get("added_by") or "a reviewer"
            size = ""
            if n["feature_type"] == "slot":
                # The plate template cuts one slot, centred on the plate (edp_b4_generation.templates).
                key = f"fc{len(feature_changes)}"
                for name in ("length", "width"):
                    b.add(
                        f"{key}.{name}",
                        f"design_graph:/nodes/{_pointer(nodes, n['id'] + '.' + name)}/attributes/value_mm",
                        "mm",
                    )
                size = f", {{{key}.length}} x {{{key}.width}} mm, cut at the centre of the plate"
            if a.get("retyped_from"):
                b.ident(a["retyped_from"])
                feature_changes.append(
                    f"{a['retyped_from']}, read as a {a.get('retyped_from_type')}, "
                    f"changed to a {n['feature_type']} ({n['id']}{size}) by {by}"
                )
            else:
                feature_changes.append(f"{n['id']} ({'a ' + n['feature_type'] + size}) added by {by}")
        else:
            continue
        b.ident(n["id"], by)
    holes = sorted(
        n["id"]
        for n in nodes
        if n["kind"] == "feature" and n.get("feature_type") == "hole" and not n["attributes"].get("removed")
    )
    b.ident(*holes)
    # Holes grouped by diameter: they usually share one, but a corrected reading can differ.
    by_diameter: dict[float, list[tuple[str, int]]] = {}
    for h in holes:
        i = _pointer(nodes, h + ".diameter")
        by_diameter.setdefault(nodes[i]["attributes"]["value_mm"], []).append((h, i))
    hole_groups: list[tuple[list[str], str]] = []  # (hole ids, claim key)
    for g, members in enumerate(by_diameter.values()):
        key = "hole.diameter" if len(by_diameter) == 1 else f"hole{g}.diameter"
        b.add(key, f"design_graph:/nodes/{members[0][1]}/attributes/value_mm", "mm")
        hole_groups.append(([h for h, _ in members], key))

    mesh = "solver_runs:/mesh"
    b.add("mesh.elements", f"{mesh}/elements")
    b.add("mesh.size_max", f"{mesh}/size_max_mm", "mm")
    b.add("mesh.size_min", f"{mesh}/size_min_mm", "mm")
    b.add("mesh.jacobian", f"{mesh}/min_scaled_jacobian")

    run0 = runs["runs"][0]
    mat = run0["material"]
    b.ident(mat["grade"], mat["row"]["handle"], runs["domain_pack"], "C3D10", "gamma_M0", "f_y", "OD-56")
    b.add("mat.fy", "solver_runs:/runs/0/material/fy_MPa", "MPa")
    b.add("mat.gamma", "solver_runs:/runs/0/material/gamma_M0")
    b.add("mat.E", "solver_runs:/runs/0/material/E_MPa", "MPa")

    lc_doc = store.documents["load_cases"]["load_cases"]
    margin_lines: list[str] = []
    governing: list[dict[str, Any]] = []
    for k, r in enumerate(runs["runs"]):
        lc_index = next(i for i, lc in enumerate(lc_doc) if lc["id"] == r["load_case_id"])
        b.ident(r["load_case_id"], r["solver_run_id"], lc_doc[lc_index].get("column_section"))
        p = f"lc{k}"
        b.add(f"{p}.force", f"solver_runs:/runs/{k}/total_force_N", "N")
        b.add(f"{p}.bx", f"load_cases:/load_cases/{lc_index}/column_footprint_mm/0", "mm")
        b.add(f"{p}.by", f"load_cases:/load_cases/{lc_index}/column_footprint_mm/1", "mm")
        b.add(f"{p}.allow", f"margins:/margins/{k}/allowable", "MPa")
        b.add(f"{p}.stress", f"margins:/margins/{k}/computed", "MPa")
        b.add(f"{p}.margin", f"margins:/margins/{k}/margin")
        b.add(f"{p}.disp", f"solver_runs:/runs/{k}/max_displacement_mm", "mm")
        for axis, name in enumerate("xyz"):
            b.add(f"{p}.{name}", f"solver_runs:/runs/{k}/max_point_mm/{axis}", "mm")
        where = store.documents["margins"]["margins"][k]["governing_location"]["handle"]
        b.ident(where)
        near = _nearest_hole(nodes, holes, r["max_point_mm"])
        verdict = (
            "below one: the plate does not carry this load as modelled"
            if b.claims[f"{p}.margin"].value < 1
            else "at or above one"
        )
        margin_lines.append(
            f"Load case {r['load_case_id']}: allowable stress {{{p}.allow}} MPa (f_y / gamma_M0); "
            f"peak von Mises stress {{{p}.stress}} MPa at x {{{p}.x}}, y {{{p}.y}}, z {{{p}.z}} mm "
            f"({where}); margin {{{p}.margin}}, {verdict}. Maximum displacement {{{p}.disp}} mm."
            + (f" The anchor hole nearest the peak is {near}." if near else "")
        )
        governing.append(
            {"load_case": r["load_case_id"], "nearest": near, "illustrative": r["illustrative_load"]}
        )

    first = runs["runs"][0]
    illustrative = any(r["illustrative_load"] for r in runs["runs"])
    envelope_text, envelope_summary, envelope_flags = compose_envelope(b, envelope_absent)
    b.section(
        "summary",
        f"Column base plate {part}, revision {revision}, steel {mat['grade']}. "
        f"Under load case {first['load_case_id']} the peak von Mises stress is {{lc0.stress}} MPa against an "
        f"allowable of {{lc0.allow}} MPa, a margin of {{lc0.margin}}"
        + (" (below one)." if b.claims["lc0.margin"].value < 1 else ".")
        + (" The load is illustrative, not a design value (OD-56)." if illustrative else "")
        + (f" {envelope_summary}" if envelope_summary else ""),
    )
    hole_text = (
        " Anchor holes "
        + "; ".join(f"{', '.join(ids)}, diameter {{{key}}} mm" for ids, key in hole_groups)
        + "."
        if holes
        else " No holes were read."
    )
    source_text = ""
    if changed:
        read = [r for r in ("length", "width", "thickness") if r not in changed]
        parts = [f"{_and(read)} read from the drawing's dimensions"] if read else []
        parts += [
            f"{r} set to {{plate.{r}}} mm for this run, where the drawing says {{drawing.{r}}} mm"
            for r in changed
        ]
        sentence = "; ".join(parts)
        source_text = f" {sentence[0].upper()}{sentence[1:]}."
    correction_text = ""
    if corrections:
        correction_text = (
            " Corrected at the reading review: "
            + "; ".join(
                f"{node} read as {{{key}.from}} mm, set to {{{key}.to}} mm by {by}"
                for node, key, by in corrections
            )
            + "."
        )
    if feature_changes:
        correction_text += " Features changed at the reading review: " + "; ".join(feature_changes) + "."
    b.section(
        "inputs",
        "Plate {plate.length} x {plate.width} x {plate.thickness} mm"
        + ("." + source_text if changed else ", read from the drawing's dimensions.")
        + correction_text
        + hole_text
        + f" Material {mat['grade']} from domain pack {runs['domain_pack']}: f_y {{mat.fy}} MPa for this "
        f"thickness ({mat['row']['handle']}), gamma_M0 {{mat.gamma}}, E {{mat.E}} MPa. "
        + " ".join(
            f"Load case {r['load_case_id']}: tension {{lc{k}.force}} N over a {{lc{k}.bx}} x {{lc{k}.by}} mm "
            "column footprint centred on the plate."
            for k, r in enumerate(runs["runs"])
        ),
    )
    b.section(
        "model",
        "Editable CadQuery script generated from the design graph by template; every script parameter traces "
        "to a drawing dimension"
        + (" or to a reading corrected at the reading review" if corrections or feature_changes else "")
        + (f", and the script marks the changed {_and(changed)} as overridden" if changed else "")
        + ". Meshed with Gmsh into {mesh.elements} second-order tetrahedra (C3D10), "
        "element size {mesh.size_max} mm down to {mesh.size_min} mm, "
        "minimum scaled Jacobian {mesh.jacobian}. "
        "Solved with CalculiX, linear static.",
    )
    b.section("margins", " ".join(margin_lines))
    b.section("envelope", envelope_text)
    flag_text = []
    if changed:
        flag_text.append(
            f"The {_and(changed)} differs from the drawing: the drawing must be revised before "
            "this design is issued."
        )
    if corrections:
        flag_text.append(
            ("Readings were" if len(corrections) > 1 else "A reading was")
            + " corrected by a person: check that the drawing states the intended value "
            "before this design is issued."
        )
    if feature_changes:
        flag_text.append(
            ("Features were" if len(feature_changes) > 1 else "A feature was")
            + " added, removed or changed by a person: check that the drawing shows the intended features "
            "before this design is issued."
        )
    if illustrative:
        flag_text.append("The load case is illustrative and must be replaced with project loads (OD-56).")
    if any(b.claims[f"lc{k}.margin"].value < 1 for k in range(len(runs["runs"]))):
        flag_text.append("At least one margin is below one.")
    flag_text.extend(envelope_flags)
    flag_text.append(
        "A peak at a fixed bore edge is mesh-sensitive, and no mesh convergence study has been run yet."
    )
    b.section("flags", " ".join(flag_text))
    b.section(
        "assumptions",
        " ".join(a[0].upper() + a[1:] + "." for a in first["assumptions"]) + f" {TEMPLATE_NOTE}",
    )
    report = Report(run_id=run_id, format="docx", sections=b.sections, claims=list(b.claims.values()))
    summary = {
        "part": part,
        "revision": revision,
        "grade": mat["grade"],
        "governing": governing,
        "overrides": {r: b.claims[f"plate.{r}"].value for r in changed},
        "corrections": {node: b.claims[f"{key}.to"].value for node, key, _ in corrections},
    }
    return Composed(report, b.identifiers, summary, b.templates)


def _and(words: list[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _nearest_hole(nodes: list[dict[str, Any]], holes: list[str], point: list[float]) -> str | None:
    best, best_d = None, math.inf
    values = {n["id"]: n["attributes"].get("value_mm") for n in nodes}
    for h in holes:
        x, y = values.get(f"{h}.x"), values.get(f"{h}.y")
        if x is None or y is None:
            continue
        d = math.hypot(point[0] - x, point[1] - y)
        if d < best_d:
            best, best_d = h, d
    return best
