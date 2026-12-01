"""Narrative writer and LLM judge for block 8 (plan Phase 6 Insight tasks 2 and 3; deck slide 40 stage 3
"Narrative Writer"; OD-6 "we will use llms as judge"; OD-66).

Both calls go through the Model Gateway (ADR-0009): this module never imports a model client and never
reads a key.

**Narrative.** The model rewrites chosen sections (the summary by default; optionally the margins and
the envelope) as readable prose. It never sees or types a number (AC-P6-02 "every number ... inserted
from the Run Store by code, never typed by the model"):

1. Masking: in each section template every claim placeholder such as ``{lc0.margin}`` becomes an
   alias ``{c<n>}``, and every other token that holds a digit (part numbers, load-case ids, grades,
   decision ids) becomes ``{t<n>}``. Identifiers are matched only as whole tokens
   (``factcheck.identifier_pattern``), so "LC-1" is not masked inside "LC-12". The model gets only the
   masked text, so no figure from the run leaves for the narrative call.
2. Validation, per section: the reply is rejected, and the template text kept, when it holds a digit
   outside a placeholder, a placeholder the section did not have (unknown, or another section's), a
   brace that is not part of a placeholder, a placeholder joined to a letter, a digit, another
   placeholder or a sign (``GLUED``: "{c1}{c2}" would print as one number, "-{c1}" as a negative one,
   "LC-{c1}" would hide a figure inside an identifier), or when it drops a placeholder the section had,
   or when the section is missing from the reply.
3. Prompt injection (docs/security/r1-security-review.md finding 2; plan §10 risk 7): the template text
   is also kept for a section whose own input matches an injection pattern of the gateway's guard
   (``edp_gateway.guard.screen``), for every section of a narrative call on which the gateway raised
   ``PROMPT_INJECTION_SUSPECTED`` (one call carries all narrated sections, so the flag cannot be traced
   to one of them), for a rewrite that itself matches a pattern, and for every rewrite when the judge
   call raised the flag. The reason is recorded in ``metrics["narrative"]["rejected"]`` and flagged
   ``NARRATIVE_REJECTED``; the gateway's own ``PROMPT_INJECTION_SUSPECTED`` flags are kept too.
4. Code puts the values back: ``{c<n>}`` becomes the claim's printed value (``factcheck.fmt``),
   ``{t<n>}`` the original token. The deterministic fact check then runs on the final report, as for the
   template report, and stays blocking (AC-P6-03).

**Judge (OD-6).** A second call (gateway role ``judge``, OD-43) reads each accepted section's masked
template (the facts the writer was given) beside the masked rewrite, and returns whether the rewrite is
faithful, the statements the facts do not support, and a score from 0 to 1 (AC-P6-04: measured; no
threshold, TBD-AC-6). The judge is advisory: it never blocks the report and never reverts the text; a
"not faithful" verdict is an information flag for the reviewer. DeepEval, which the plan names for this
(plan §7 Reports), is not used yet (OD-66).

Every call is recorded for lineage in ``metrics["model_calls"]``
(``{"purpose", "model", "prompt_version", "data_class"}``; ``edp_catalogue.lineage``).
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any, cast, get_args

from pydantic import BaseModel, Field

from edp_b8_report.compose import PLACEHOLDER, TEMPLATE_NOTE
from edp_b8_report.factcheck import fmt, identifier_pattern
from edp_contracts import Flag
from edp_contracts.artifacts.report import Report, SectionKey
from edp_gateway import CompletionRequest, DataClass, Gateway, guard

SERVICE = "b8_report"
NARRATIVE_PROMPT_VERSION = "b8-narrative-1"
JUDGE_PROMPT_VERSION = "b8-judge-1"
NARRATABLE: tuple[SectionKey, ...] = ("summary", "margins", "envelope")
DEFAULT_SECTIONS: tuple[SectionKey, ...] = ("summary",)  # starting value, not a plan value (OD-66)
DATA_CLASSES = frozenset(get_args(DataClass))

ALIAS = re.compile(r"\{([ct]\d+)\}")
ANY_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
# A token that holds a digit and is not a claim: "C3D10", "LC-1", "AC-P5-02", "gamma_M0".
DIGIT_TOKEN = re.compile(r"(?:\w+[.\-/:])*\w*\d\w*(?:[.\-/:]\w+)*")
# A placeholder joined to a word character, to another placeholder, or by a sign or separator to text
# that would make the printed value part of a longer number or token. "{c1}.", "{c1}, " and "({c1})" pass.
_ALIAS = r"\{[ct]\d+\}"
GLUED = re.compile(rf"[\w}}+\-.,/:]{_ALIAS}|{_ALIAS}[\w{{]|{_ALIAS}[.,\-/:](?=[\w{{])")
INJECTION = "PROMPT_INJECTION_SUSPECTED"

NARRATIVE_INSTRUCTIONS = """You rewrite sections of an engineering design report as clear, readable
prose for an engineer.

The data holds a JSON object with the sections to rewrite. Each has a "key" and a "template" text.
Every number, and every name or code that contains a digit, appears in a template only as a placeholder
in braces, such as {c3} or {t2}. Code replaces each placeholder with its value after you answer.

Rules:
1. Copy placeholders exactly, braces included. Use every placeholder of a section at least once in that
   section's text, and only placeholders from that section's template.
2. Never write a digit (0 to 9) outside a placeholder. Do not round, convert, add, compare or compute
   anything, and do not write new numbers as words. Keep wording such as "below one" where the
   template has it.
3. Keep each unit written after its placeholder, as in the template.
4. Keep the meaning: every verdict, warning, limitation and decision reference stays. Add no fact,
   cause, recommendation or judgement that the template does not state.

Return JSON: {"sections": [{"key": "<key>", "text": "<rewritten text>"}]}, one entry for each section
given, with the same keys."""

JUDGE_INSTRUCTIONS = """You check rewritten sections of an engineering design report against the facts
they were written from.

The data holds a JSON object with sections. Each has a "key", the "facts" (the source text) and the
"rewritten" text. Placeholders in braces, such as {c3} or {t2}, stand for values that code fills in
later; the same placeholder means the same value in both texts.

Return JSON with:
- "faithful": true only when every statement in every rewritten text is supported by its facts, and no
  verdict, warning or limitation in the facts is lost or reversed.
- "unsupported": each rewritten statement that the facts do not support, and each verdict, warning or
  limitation that the rewrite lost or reversed (start those with "lost: "). Quote briefly. Empty when
  faithful.
- "score": the share of rewritten statements that the facts support, from 0 to 1.
Do not judge style or length."""


class NarrativeSection(BaseModel):
    key: str
    text: str


class NarrativeReply(BaseModel):
    sections: list[NarrativeSection]


class JudgeReply(BaseModel):
    faithful: bool
    unsupported: list[str]
    score: float = Field(ge=0, le=1)


@dataclass
class Masked:
    """Section templates with every digit behind a placeholder, and what each placeholder stands for."""

    texts: dict[str, str] = field(default_factory=dict)  # section key -> masked template
    claim_of: dict[str, str] = field(default_factory=dict)  # "c<n>" -> claim id
    literal_of: dict[str, str] = field(default_factory=dict)  # "t<n>" -> token as written

    def used(self, key: str) -> set[str]:
        return set(ALIAS.findall(self.texts[key]))


def mask(templates: dict[str, str], keys: list[SectionKey], identifiers: list[str]) -> Masked:
    m = Masked()
    by_claim: dict[str, str] = {}
    by_literal: dict[str, str] = {}
    idents = identifier_pattern([i for i in identifiers if any(ch.isdigit() for ch in i)])
    token = re.compile("|".join(([idents.pattern] if idents else []) + [DIGIT_TOKEN.pattern]))

    def claim_alias(cid: str) -> str:
        if cid not in by_claim:
            by_claim[cid] = f"c{len(by_claim) + 1}"
            m.claim_of[by_claim[cid]] = cid
        return "{" + by_claim[cid] + "}"

    def literal_alias(match: re.Match[str]) -> str:
        lit = match.group()
        if lit not in by_literal:
            by_literal[lit] = f"t{len(by_literal) + 1}"
            m.literal_of[by_literal[lit]] = lit
        return "{" + by_literal[lit] + "}"

    for key in keys:
        template, out, pos = templates[key], [], 0
        for ph in PLACEHOLDER.finditer(template):
            out.append(token.sub(literal_alias, template[pos : ph.start()]))
            out.append(claim_alias(ph.group(1)))
            pos = ph.end()
        out.append(token.sub(literal_alias, template[pos:]))
        m.texts[key] = "".join(out)
    return m


def problem(text: str, allowed: set[str]) -> str | None:
    """Why a rewritten section cannot be used, or None when it can."""
    if not text.strip():
        return "empty text"
    found = ANY_PLACEHOLDER.findall(text)
    unknown = sorted(set(found) - allowed)
    if unknown:
        return f"placeholder not in this section's template: {', '.join('{' + u + '}' for u in unknown)}"
    dropped = sorted(allowed - set(found))
    if dropped:
        return f"dropped placeholder: {', '.join('{' + d + '}' for d in dropped)}"
    rest = ANY_PLACEHOLDER.sub(" ", text)
    if "{" in rest or "}" in rest:
        return "brace outside a placeholder"
    glued = GLUED.search(text)
    if glued:
        return f"placeholder joined to the text beside it: {glued.group()!r}"
    digits = sum(ch.isdigit() for ch in rest)
    if digits:
        return f"{digits} digit(s) outside a placeholder"
    return None


def unmask(text: str, m: Masked, values: dict[str, float]) -> tuple[str, list[str]]:
    """Text with values put back by code, and the claim ids it cites."""
    cited: list[str] = []

    def put(match: re.Match[str]) -> str:
        alias = match.group(1)
        if alias in m.claim_of:
            cited.append(m.claim_of[alias])
            return fmt(values[m.claim_of[alias]])
        return m.literal_of[alias]

    return ALIAS.sub(put, text), sorted(set(cited))


def sections_param(params: dict[str, Any]) -> tuple[list[SectionKey], str | None]:
    """The sections to narrate (``params["narrative_sections"]``), or a reason the value is unusable."""
    raw = params.get("narrative_sections")
    if raw is None:
        return list(DEFAULT_SECTIONS), None
    if not isinstance(raw, list) or not raw or any(k not in NARRATABLE for k in raw):
        return [], f"narrative_sections must be a non-empty list drawn from {list(NARRATABLE)}"
    return [cast(SectionKey, k) for k in dict.fromkeys(raw)], None


def data_class_param(params: dict[str, Any]) -> DataClass:
    """The run's data class (OD-39); a missing or unknown value is treated as client data."""
    value = params.get("data_class", "client")
    return cast(DataClass, value) if value in DATA_CLASSES else "client"


@dataclass
class Outcome:
    report: Report
    flags: list[Flag]
    narrative: dict[str, Any]
    judge: dict[str, Any] | None
    model_calls: list[dict[str, str]]


def fallback(report: Report, reason: str) -> Outcome:
    """The template report, unchanged, with no flag (the gateway is not configured or the run opted out)."""
    return Outcome(report, [], {"source": "template", "reason": reason}, None, [])


def write(
    gateway: Gateway,
    report: Report,
    templates: dict[str, str],
    identifiers: list[str],
    keys: list[SectionKey],
    data_class: DataClass,
    run_id: str,
) -> Outcome:
    """Narrate ``keys`` through the gateway, validate, substitute, then ask the judge."""
    m = mask(templates, keys, identifiers)
    # Each section's own input, screened as sent (masked) and as written (masking can split a match).
    suspected = {k: sorted(set(guard.screen(m.texts[k])) | set(guard.screen(templates[k]))) for k in keys}
    calls: list[dict[str, str]] = []
    flags: list[Flag] = []
    narrative: dict[str, Any] = {"prompt_version": NARRATIVE_PROMPT_VERSION, "sections": list(keys)}
    payload = {"sections": [{"key": k, "template": m.texts[k]} for k in keys]}
    try:
        result = gateway.complete(
            CompletionRequest(
                service=SERVICE,
                role="text",
                instructions=NARRATIVE_INSTRUCTIONS,
                prompt_version=NARRATIVE_PROMPT_VERSION,
                inputs=[json.dumps(payload, ensure_ascii=False)],
                data_class=data_class,
                run_id=run_id,
            ),
            output_model=NarrativeReply,
        )
    except Exception as exc:  # noqa: BLE001 - any gateway failure keeps the template report
        reason = f"narrative call failed: {type(exc).__name__}: {exc}"[:300]
        flags.append(
            Flag(code="NARRATIVE_FAILED", severity="info", message=f"{reason}; the template text is kept")
        )
        return Outcome(report, flags, narrative | {"source": "template", "reason": reason}, None, calls)
    calls.append(_call("narrative", result.usage.model, NARRATIVE_PROMPT_VERSION, data_class))
    flags.extend(result.flags)
    narrative["model"] = result.usage.model
    reply: NarrativeReply = result.parsed
    replies = {s.key: s.text for s in reply.sections}
    values = {c.id: c.value for c in report.claims}
    call_flagged = any(f.code == INJECTION for f in result.flags)
    accepted: dict[str, tuple[str, list[str]]] = {}
    rejected: dict[str, str] = {}

    def reject(key: str, why: str) -> None:
        rejected[key] = why
        flags.append(
            Flag(
                code="NARRATIVE_REJECTED",
                severity="info",
                message=f"section {key}: {why}; the template text is kept",
            )
        )

    for key in keys:
        text = replies.get(key)
        if text is None:
            reject(key, "section missing from the reply")
            continue
        why = problem(text, m.used(key))
        if why is None and suspected[key]:
            why = f"{INJECTION}: the section's input matches injection pattern(s) {', '.join(suspected[key])}"
        elif why is None and call_flagged:
            why = f"{INJECTION}: raised on the narrative call, which carries every narrated section"
        elif why is None and guard.screen(text):
            why = f"{INJECTION}: the rewrite matches injection pattern(s) {', '.join(guard.screen(text))}"
        if why is None:
            accepted[key] = unmask(text, m, values)
        else:
            reject(key, why)

    judge: dict[str, Any] | None = None
    if accepted:
        judge = _judge(gateway, {k: (m.texts[k], replies[k]) for k in accepted}, data_class, run_id)
    if judge is not None and judge.get("status") == "ok":
        calls.append(_call("judge", judge["model"], JUDGE_PROMPT_VERSION, data_class))
        judge_flags: list[Flag] = judge.pop("gateway_flags")
        flags.extend(judge_flags)
        if any(f.code == INJECTION for f in judge_flags):
            # The facts the judge reads were screened above, so the match is in a rewrite; one call carries
            # every rewrite, so none of them is kept.
            for done in sorted(accepted):
                reject(done, f"{INJECTION}: raised on the judge call, which reads the rewrite")
            accepted = {}
        elif not judge["faithful"]:
            flags.append(
                Flag(
                    code="NARRATIVE_JUDGED_UNFAITHFUL",
                    severity="info",
                    message="the LLM judge found rewritten statements the template facts do not support: "
                    + "; ".join(judge["unsupported"])[:500],
                )
            )
    narrative |= {"source": "model" if accepted else "template", "accepted": sorted(accepted)}
    narrative["rejected"] = rejected
    if not accepted:
        narrative["reason"] = "every narrated section was rejected"
        return Outcome(report, flags, narrative, judge, calls)
    sections = []
    for s in report.sections:
        if s.key in accepted:
            text, cited = accepted[s.key]
            s = s.model_copy(update={"text": text, "claim_ids": cited})
        elif s.key == "assumptions" and judge is not None and s.text.endswith(TEMPLATE_NOTE):
            # compose ends the section with the note; only that sentence is swapped, never a substring
            # of the solver's assumptions (both sentences hold no digit).
            note = _note(sorted(accepted), judge)
            s = s.model_copy(update={"text": s.text[: -len(TEMPLATE_NOTE)] + note})
        sections.append(s)
    return Outcome(report.model_copy(update={"sections": sections}), flags, narrative, judge, calls)


def _judge(
    gateway: Gateway, pairs: dict[str, tuple[str, str]], data_class: DataClass, run_id: str
) -> dict[str, Any]:
    base: dict[str, Any] = {"prompt_version": JUDGE_PROMPT_VERSION, "sections": sorted(pairs)}
    if "judge" not in gateway.config.models:
        return base | {
            "status": "not_run",
            "reason": "no model configured for role 'judge' (EDP_LLM_MODEL_JUDGE)",
        }
    payload = {"sections": [{"key": k, "facts": f, "rewritten": r} for k, (f, r) in pairs.items()]}
    try:
        result = gateway.complete(
            CompletionRequest(
                service=SERVICE,
                role="judge",
                instructions=JUDGE_INSTRUCTIONS,
                prompt_version=JUDGE_PROMPT_VERSION,
                inputs=[json.dumps(payload, ensure_ascii=False)],
                data_class=data_class,
                run_id=run_id,
            ),
            output_model=JudgeReply,
        )
    except Exception as exc:  # noqa: BLE001 - the judge is advisory; its failure is recorded, not raised
        return base | {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:300]}
    verdict: JudgeReply = result.parsed
    return base | {
        "status": "ok",
        "model": result.usage.model,
        "faithful": verdict.faithful,
        "unsupported": verdict.unsupported,
        "score": verdict.score,
        "gateway_flags": list(result.flags),
    }


def _note(keys: list[str], judge: dict[str, Any]) -> str:
    """The assumptions sentence that replaces ``TEMPLATE_NOTE``; it holds no digit."""
    names = keys[0] if len(keys) == 1 else f"{', '.join(keys[:-1])} and {keys[-1]}"
    note = (
        f"The {names} text was rewritten as prose by a language model through the Model Gateway from the "
        "template; the model typed no number: every number was inserted by code from the Run Store, and the "
        "fact check ran on the final text."
    )
    if judge.get("status") != "ok":
        return note + " No LLM judge checked the rewrite."
    if judge["faithful"]:
        return note + " An LLM judge found the rewrite faithful to the template."
    return note + " An LLM judge found statements the template does not support; see the run's flags."


def _call(purpose: str, model: str, prompt_version: str, data_class: DataClass) -> dict[str, str]:
    return {"purpose": purpose, "model": model, "prompt_version": prompt_version, "data_class": data_class}
