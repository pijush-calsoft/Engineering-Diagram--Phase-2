"""The failure-envelope section of the report, from block 7's ``envelope`` artifact (plan Phase 6
Insight tasks 1 and 2: the template has an envelope section, and every number comes from the Run
Store; plan §2.1 B7 to B8; acceptance-criteria.md §6 and §7).

Run Store documents added for the section:

- ``envelope``: the ``Envelopes`` document block 7 wrote, as stored. Claims point into it, for
  example ``envelope:/envelopes/0/boundaries/0/value``.
- ``envelope_counts``: how many DoE points of each role the envelope holds. Block 8 counts them from
  ``envelope:/envelopes/<k>/points``; the contract stores the points, not the counts.
- ``acceptance``: the acceptance target the section compares against, AC-P5-02 "surrogate error on
  held-out DoE points <= 5 %" (plan Phase 5 exit criteria, acceptance-criteria.md §6), held as the
  fraction 0.05 because ``SurrogateFit.holdout_error`` is a relative error.

Whether the intervals are calibrated (AC-P5-03) is not judged here: the test for "calibrated 90 %
intervals" is not specified (TBD-AC-5), so the section reports the observed coverage and its count.

Free text block 7 wrote (method names, notes, assumptions) is printed as written and registered as
an identifier, so numbers inside it are not fact-checked; every number block 8 states is a claim.
"""

from typing import TYPE_CHECKING, Any

from edp_contracts.artifacts.envelope import Envelopes

if TYPE_CHECKING:
    from edp_b8_report.compose import Builder

# Plan Phase 5 exit criteria (acceptance-criteria.md §6, AC-P5-02): hold-out error at most 5 %.
ACCEPTANCE: dict[str, Any] = {"AC-P5-02": {"holdout_error_max": 0.05}}

NOT_BUILT = "Not computed: the surrogate and failure-envelope block is not built yet."
SKIPPED = "Not computed: the surrogate and failure-envelope block passed this run through."
EMPTY = "Not computed: the surrogate and failure-envelope block returned no envelope."


def run_store_documents(raw: dict[str, Any]) -> dict[str, Any]:
    """The Run Store documents for one ``envelope`` artifact. Raises ``pydantic.ValidationError`` when
    the document is not an ``Envelopes`` record."""
    envelopes = Envelopes.model_validate(raw).envelopes
    counts = []
    for e in envelopes:
        roles = [p.role for p in e.points]
        holdout, spot = roles.count("holdout"), roles.count("spot_check")
        counts.append(
            {
                "points": len(roles),
                "train": roles.count("train"),
                "holdout": holdout,
                "spot_check": spot,
                "coverage_points": holdout + spot,
            }
        )
    return {"envelope": raw, "envelope_counts": {"envelopes": counts}, "acceptance": ACCEPTANCE}


def _key(name: str) -> str:
    """A dictionary key as a JSON-pointer segment (RFC 6901)."""
    return name.replace("~", "~0").replace("/", "~1")


def _sentence(text: str) -> str:
    text = text.strip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def compose_envelope(b: "Builder", absent: str) -> tuple[str, str | None, list[str]]:
    """Section template, summary sentence (None without a boundary) and flag sentences."""
    docs = b.store.documents
    if "envelope" not in docs:
        return absent, None, []
    envelopes = docs["envelope"].get("envelopes") or []
    if not envelopes:
        return EMPTY, None, []
    paragraphs: list[str] = []
    summary: str | None = None
    flags: list[str] = []
    for k, env in enumerate(envelopes):
        text, boundary, above = _one(b, k, env)
        paragraphs.append(text)
        summary = summary or boundary
        if above:
            flags.append(
                f"For load case {env['load_case_id']} the surrogate hold-out error is above the AC-P5-02 "
                "target, so the envelope is indicative only."
            )
    return " ".join(paragraphs), summary, flags


def _one(b: "Builder", k: int, env: dict[str, Any]) -> tuple[str, str | None, bool]:
    p, ref = f"env{k}", f"envelope:/envelopes/{k}"
    lc = env["load_case_id"]
    b.ident(lc)
    units = {v["name"]: f" {v['unit']}" if v.get("unit") else "" for v in env.get("variables") or []}
    b.ident(*units)
    out: list[str] = []

    counts = f"envelope_counts:/envelopes/{k}"
    for name in ("points", "train", "holdout", "spot_check", "coverage_points"):
        b.add(f"{p}.n_{name}", f"{counts}/{name}")
    method = env.get("doe_method") or "design of experiments"
    b.ident(method)
    ranges = []
    for j, v in enumerate(env.get("variables") or []):
        u = units[v["name"]]
        for field in ("low", "high", "nominal"):
            b.add(f"{p}.v{j}.{field}", f"{ref}/variables/{j}/{field}", u.strip() or None)
        ranges.append(
            f"{v['name']} from {{{p}.v{j}.low}} to {{{p}.v{j}.high}}{u} (this run {{{p}.v{j}.nominal}}{u})"
        )
    out.append(
        f"Load case {lc}: {method}, {{{p}.n_points}} solver runs ({{{p}.n_train}} training, "
        f"{{{p}.n_holdout}} hold-out, {{{p}.n_spot_check}} spot checks)"
        + (f" over {'; '.join(ranges)}." if ranges else ".")
    )

    above = False
    s = env.get("surrogate")
    if s:
        b.ident(s["method"], s["target"], s.get("holdout_error_definition"), s.get("registry_uri"))
        out.append(f"Surrogate: {s['method']}, predicting {s['target']}.")
        if s.get("holdout_error") is not None:
            b.add(f"{p}.holdout_error", f"{ref}/surrogate/holdout_error")
            b.add("target.holdout_error", "acceptance:/AC-P5-02/holdout_error_max")
            above = b.claims[f"{p}.holdout_error"].value > b.claims["target.holdout_error"].value
            definition = s.get("holdout_error_definition") or ""
            out.append(
                f"Hold-out error {{{p}.holdout_error}}"
                + (f" ({definition})" if definition else "")
                + " against the AC-P5-02 target of at most {target.holdout_error}: "
                + ("above the target." if above else "within the target.")
            )
        else:
            out.append("No hold-out error was recorded, so AC-P5-02 is not shown to be met.")
        if s.get("interval_coverage") is not None:
            b.add(f"{p}.interval_level", f"{ref}/surrogate/interval_level")
            b.add(f"{p}.coverage", f"{ref}/surrogate/interval_coverage")
            out.append(
                f"Prediction interval at the {{{p}.interval_level}} level: observed coverage "
                f"{{{p}.coverage}} on {{{p}.n_coverage_points}} hold-out and spot-check points; the "
                "calibration test is not defined yet (TBD-AC-5)."
            )
        if s.get("registry_uri"):
            out.append(f"Fitted model registered at {s['registry_uri']}.")
    else:
        out.append("No surrogate was fitted.")

    summary: str | None = None
    for i, bd in enumerate(env.get("boundaries") or []):
        q = f"{p}.b{i}"
        var, u = bd["variable"], units.get(bd["variable"], "")
        note = _sentence(bd.get("note") or "")
        b.ident(var, note)
        b.add(f"{q}.threshold", f"{ref}/boundaries/{i}/threshold")
        if bd.get("value") is None:
            text = f"The predicted margin does not reach {{{q}.threshold}} for {var} in the range studied."
        else:
            b.add(f"{q}.value", f"{ref}/boundaries/{i}/value", u.strip() or None)
            bounds = [f for f in ("value_low", "value_high") if bd.get(f) is not None]
            for f in bounds:
                b.add(f"{q}.{f}", f"{ref}/boundaries/{i}/{f}", u.strip() or None)
            band = ""
            if len(bounds) == 2:
                band = f", uncertainty band {{{q}.value_low}} to {{{q}.value_high}}{u}"
            elif bounds:
                band = f"; only one interval bound crosses in the range, at {{{q}.{bounds[0]}}}{u}"
            text = f"The predicted margin reaches {{{q}.threshold}} at {var} {{{q}.value}}{u}{band}."
            if summary is None:
                summary = (
                    f"The failure envelope for load case {lc} puts the predicted margin at "
                    f"{{{q}.threshold}} at {var} {{{q}.value}}{u}{band}."
                )
        if note:
            text += f" {note}"
        out.append(text)

    sens = env.get("sensitivity")
    if sens:
        b.ident(sens["method"], sens["output"])
        b.add(f"{p}.sens.samples", f"{ref}/sensitivity/samples")
        names = sorted(set(sens.get("first_order") or {}) | set(sens.get("total_order") or {}))
        b.ident(*names)
        parts = []
        for j, name in enumerate(names):
            vals = []
            for label, field in (("S1", "first_order"), ("ST", "total_order")):
                if name in (sens.get(field) or {}):
                    b.add(f"{p}.sens.{label}{j}", f"{ref}/sensitivity/{field}/{_key(name)}")
                    vals.append(f"{label} {{{p}.sens.{label}{j}}}")
            parts.append(f"{name} {', '.join(vals)}")
        out.append(
            f"Sensitivity of {sens['output']} ({sens['method']}, {{{p}.sens.samples}} samples): "
            + "; ".join(parts)
            + "."
        )

    spots = []
    for i, pt in enumerate(env.get("points") or []):
        if pt.get("role") != "spot_check":
            continue
        q = f"{p}.spot{i}"
        b.ident(*pt["inputs"])
        where: list[str] = []
        for name in sorted(pt["inputs"]):
            u = units.get(name, "")
            b.add(f"{q}.in.{len(where)}", f"{ref}/points/{i}/inputs/{_key(name)}", u.strip() or None)
            where.append(f"{name} {{{q}.in.{len(where)}}}{u}")
        result = ""
        if "margin" in (pt.get("outputs") or {}):
            b.add(f"{q}.margin", f"{ref}/points/{i}/outputs/margin")
            result = f": solver margin {{{q}.margin}}"
        spots.append(", ".join(where) + result)
    out.append(
        "Solver spot checks near the boundary: " + "; ".join(spots) + "."
        if spots
        else "No solver spot checks were run."
    )

    if env.get("illustrative_load"):
        out.append("The load is illustrative, not a design value (OD-56), so this envelope is too.")
    assumptions = [_sentence(a) for a in env.get("assumptions") or [] if a.strip()]
    b.ident(*assumptions)
    if assumptions:
        out.append("Envelope assumptions: " + " ".join(assumptions))
    return " ".join(out), summary, above
