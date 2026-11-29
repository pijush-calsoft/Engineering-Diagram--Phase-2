"""Block 8 narrative writer and LLM judge, with a fake model behind the real Model Gateway (no network,
no key, no cost). The replies are test inputs, not plan values.
"""

import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from test_b8_envelope_pdf import LOC, envelopes, make_setup
from test_b8_report import documents

from edp_b8_report import InsightReport, RunStore, narrative
from edp_b8_report.compose import TEMPLATE_NOTE, compose_parts
from edp_b8_report.narrative import (
    JUDGE_PROMPT_VERSION,
    NARRATIVE_PROMPT_VERSION,
    mask,
    problem,
    sections_param,
)
from edp_contracts import Artifact, BlockRequest
from edp_gateway import Gateway, GatewayConfig
from edp_gateway.backend import Reply

DATA = re.compile(r'<data id="1">\n(.*)\n</data>', re.DOTALL)
ALIAS = re.compile(r"\{[ct]\d+\}")
Narrate = Callable[[dict[str, str]], dict[str, str]]


def keep(templates: dict[str, str]) -> dict[str, str]:
    """A rewrite that keeps every placeholder and adds words only."""
    return {k: f"In short, {t[0].lower()}{t[1:]}" for k, t in templates.items()}


class FakeModel:
    def __init__(self, narrate: Narrate = keep, verdict: dict[str, Any] | None = None, fail: bool = False):
        self.narrate, self.fail = narrate, fail
        self.verdict = verdict or {"faithful": True, "unsupported": [], "score": 1.0}
        self.calls: list[dict[str, Any]] = []

    def complete(self, model: str, messages: list[dict[str, Any]], **options: Any) -> Reply:
        self.calls.append({"model": model, "messages": messages, "options": options})
        if self.fail:
            raise TimeoutError("the model did not answer")
        payload = json.loads(DATA.search(messages[1]["content"][0]["text"]).group(1))  # type: ignore[union-attr]
        if model.endswith("m-judge"):
            body: dict[str, Any] = self.verdict
        else:
            texts = self.narrate({s["key"]: s["template"] for s in payload["sections"]})
            body = {"sections": [{"key": k, "text": t} for k, t in texts.items()]}
        return Reply(json.dumps(body), model, 100, 50, 0.001, "test")

    def embed(self, model: str, texts: list[str], **options: Any) -> Any:
        raise NotImplementedError

    def payload(self, i: int) -> dict[str, Any]:
        return json.loads(DATA.search(self.calls[i]["messages"][1]["content"][0]["text"]).group(1))  # type: ignore[union-attr]


def gateway(tmp_path, fake: FakeModel, roles: tuple[str, ...] = ("text", "judge")) -> Gateway:
    cfg = GatewayConfig(
        api_key="k",
        provider="openai",
        models={r: f"m-{r}" for r in roles},
        embedding_model=None,
        budget_usd=None,
        redact_terms=(),
        timeout_s=None,
        max_retries=None,
        data_dir=tmp_path / "gw",
    )
    return Gateway(cfg, backend=fake)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    return make_setup(tmp_path, monkeypatch)


def run(setup, gw: Gateway | None, envelope: bool = False, **params: Any):
    store, inputs = setup
    if envelope:
        store.files["mem://in/envelope"] = json.dumps(envelopes()).encode()
        inputs = inputs + [
            Artifact(kind="envelope", uri="mem://in/envelope", schema_version="0.1.0", sources=[LOC])
        ]
    req = BlockRequest(run_id="run-1", inputs=inputs, params={"domain_pack": "construction", **params})
    result = InsightReport(store, gateway=gw).run(req)
    report = json.loads(store.read(next(a.uri for a in result.outputs if a.kind == "report")))
    return result, {s["key"]: s for s in report["sections"]}


def template_sections(setup, **params: Any) -> dict[str, dict[str, Any]]:
    return run(setup, None, narrative=False, **params)[1]


# ---- masking and validation ------------------------------------------------------------------


def test_masking_hides_every_digit_behind_a_placeholder():
    store = RunStore(documents())
    c = compose_parts("run-1", store)
    m = mask(c.templates, ["summary", "margins"], c.identifiers)
    for text in m.texts.values():
        assert not re.search(r"\d", ALIAS.sub("", text)), text
    # identifiers that hold digits are placeholders too, and come back as written
    assert {"EDP-BP-0001", "S355JR", "LC-1"} <= set(m.literal_of.values())
    assert set(m.claim_of.values()) >= {"lc0.stress", "lc0.allow", "lc0.margin"}


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Margin {c1} at {t1}.", None),
        ("Margin {c1} at {t1}, 24 mm.", "2 digit(s) outside a placeholder"),
        ("Margin {c1} at {t1} and {c9}.", "placeholder not in this section's template: {c9}"),
        ("Margin {c1} at {t1} and {margin}.", "placeholder not in this section's template: {margin}"),
        ("Margin {c1}.", "dropped placeholder: {t1}"),
        ("Margin {c1} at {t1} }", "brace outside a placeholder"),
        ("  ", "empty text"),
    ],
)
def test_problem_rules(text, reason):
    assert problem(text, {"c1", "t1"}) == reason


def test_sections_param():
    assert sections_param({}) == (["summary"], None)
    assert sections_param({"narrative_sections": ["margins", "summary"]}) == (["margins", "summary"], None)
    assert sections_param({"narrative_sections": ["inputs"]})[1]


# ---- the block -------------------------------------------------------------------------------


def test_accepted_narrative_has_numbers_put_in_by_code_and_passes_the_fact_check(setup, tmp_path):
    fake = FakeModel()
    gw = gateway(tmp_path, fake)
    result, sections = run(setup, gw, data_class="synthetic")
    base = template_sections(setup)
    assert result.status == "needs_review"
    assert [f.code for f in result.flags] == ["SIGN_OFF_REQUIRED"]
    assert result.metrics["fact_check_problems"] == []
    summary = sections["summary"]
    assert summary["text"] == "In short, " + base["summary"]["text"][0].lower() + base["summary"]["text"][1:]
    assert summary["claim_ids"] == base["summary"]["claim_ids"]
    assert sections["margins"] == base["margins"]  # not asked for: template kept
    assert TEMPLATE_NOTE not in sections["assumptions"]["text"]
    assert "the model typed no number" in sections["assumptions"]["text"]
    # the model never saw a figure: only placeholders hold digits in what was sent
    sent = fake.payload(0)["sections"][0]["template"]
    assert not re.search(r"\d", ALIAS.sub("", sent)) and "172" not in json.dumps(fake.payload(0))
    assert result.metrics["narrative"]["source"] == "model"
    assert result.metrics["narrative"]["accepted"] == ["summary"]
    assert result.metrics["model_calls"] == [
        {
            "purpose": "narrative",
            "model": "openai/m-text",
            "prompt_version": NARRATIVE_PROMPT_VERSION,
            "data_class": "synthetic",
        },
        {
            "purpose": "judge",
            "model": "openai/m-judge",
            "prompt_version": JUDGE_PROMPT_VERSION,
            "data_class": "synthetic",
        },
    ]
    assert result.metrics["judge"]["faithful"] is True and result.metrics["judge"]["score"] == 1.0


def test_all_three_sections_with_an_envelope(setup, tmp_path):
    result, sections = run(
        setup,
        gateway(tmp_path, FakeModel()),
        envelope=True,
        narrative_sections=["summary", "margins", "envelope"],
    )
    assert result.status == "needs_review" and result.metrics["fact_check_problems"] == []
    assert result.metrics["narrative"]["accepted"] == ["envelope", "margins", "summary"]
    assert "uncertainty band 13.1 to 14.3 mm" in sections["envelope"]["text"]
    assert sections["envelope"]["text"].startswith("In short, ")


@pytest.mark.parametrize(
    ("narrate", "reason"),
    [
        (lambda t: {k: v + " The bolts are 24 mm." for k, v in t.items()}, "digit(s) outside a placeholder"),
        (
            lambda t: {k: v + " See {c99}." for k, v in t.items()},
            "placeholder not in this section's template",
        ),
        (lambda t: {k: "A short summary." for k in t}, "dropped placeholder"),
        (lambda t: {}, "section missing from the reply"),
    ],
)
def test_rejected_narrative_keeps_the_template_text(setup, tmp_path, narrate, reason):
    fake = FakeModel(narrate)
    result, sections = run(setup, gateway(tmp_path, fake))
    assert result.status == "needs_review" and result.metrics["fact_check_problems"] == []
    assert [(f.code, f.severity) for f in result.flags] == [
        ("SIGN_OFF_REQUIRED", "review"),
        ("NARRATIVE_REJECTED", "info"),
    ]
    assert sections == template_sections(setup)
    assert reason in result.metrics["narrative"]["rejected"]["summary"]
    assert result.metrics["narrative"]["source"] == "template"
    assert "judge" not in result.metrics and len(fake.calls) == 1  # nothing accepted, nothing judged
    assert [c["purpose"] for c in result.metrics["model_calls"]] == ["narrative"]


def test_judge_result_is_recorded_and_does_not_block(setup, tmp_path):
    verdict = {"faithful": False, "unsupported": ["says the plate is safe"], "score": 0.5}
    fake = FakeModel(verdict=verdict)
    result, sections = run(setup, gateway(tmp_path, fake))
    assert result.status == "needs_review"
    assert [f.code for f in result.flags] == ["SIGN_OFF_REQUIRED", "NARRATIVE_JUDGED_UNFAITHFUL"]
    judge = result.metrics["judge"]
    assert (judge["status"], judge["faithful"], judge["unsupported"], judge["score"]) == (
        "ok",
        False,
        ["says the plate is safe"],
        0.5,
    )
    assert judge["prompt_version"] == JUDGE_PROMPT_VERSION and judge["sections"] == ["summary"]
    assert "statements the template does not support" in sections["assumptions"]["text"]
    # the judge read the facts the writer was given beside the rewrite, both masked
    (pair,) = fake.payload(1)["sections"]
    assert pair["facts"] == fake.payload(0)["sections"][0]["template"]
    assert pair["rewritten"].startswith("In short, ")


def test_without_a_judge_model_the_narrative_stays_and_the_judge_is_not_run(setup, tmp_path):
    result, sections = run(setup, gateway(tmp_path, FakeModel(), roles=("text",)))
    assert [f.code for f in result.flags] == ["SIGN_OFF_REQUIRED"]
    assert result.metrics["judge"]["status"] == "not_run"
    assert [c["purpose"] for c in result.metrics["model_calls"]] == ["narrative"]
    assert "No LLM judge checked the rewrite." in sections["assumptions"]["text"]


def test_without_a_gateway_the_template_stays_and_no_flag_is_added(setup):
    result, sections = run(setup, None)
    assert [f.code for f in result.flags] == ["SIGN_OFF_REQUIRED"]
    assert result.metrics["narrative"] == {
        "source": "template",
        "reason": "no model configured for role 'text' (EDP_LLM_MODEL_TEXT)",
    }
    assert result.metrics["model_calls"] == [] and "judge" not in result.metrics
    assert TEMPLATE_NOTE in sections["assumptions"]["text"]


def test_a_model_without_a_key_is_not_called(setup, monkeypatch):
    monkeypatch.setenv("EDP_LLM_MODEL_TEXT", "m-text")
    result, _ = run(setup, None)
    assert [f.code for f in result.flags] == ["SIGN_OFF_REQUIRED"]
    assert result.metrics["narrative"]["reason"] == "OPENAI_API_KEY is not set"


def test_narrative_can_be_turned_off_for_a_run(setup, tmp_path):
    fake = FakeModel()
    result, _ = run(setup, gateway(tmp_path, fake), narrative=False)
    assert fake.calls == [] and result.metrics["narrative"]["source"] == "template"


def test_a_failed_call_keeps_the_template_with_an_info_flag(setup, tmp_path):
    result, sections = run(setup, gateway(tmp_path, FakeModel(fail=True)))
    assert result.status == "needs_review"
    assert [(f.code, f.severity) for f in result.flags] == [
        ("SIGN_OFF_REQUIRED", "review"),
        ("NARRATIVE_FAILED", "info"),
    ]
    assert sections == template_sections(setup)
    assert "TimeoutError" in result.metrics["narrative"]["reason"] and result.metrics["model_calls"] == []


@pytest.mark.parametrize(("params", "expected"), [({}, "client"), ({"data_class": "synthetic"}, "synthetic")])
def test_the_run_data_class_reaches_the_gateway(setup, tmp_path, params, expected):
    gw = gateway(tmp_path, FakeModel())
    result, _ = run(setup, gw, **params)
    rows = gw.usage.calls()
    assert [r["data_class"] for r in rows] == [expected, expected]
    assert sorted((r["service"], r["role"], r["prompt_version"]) for r in rows) == [
        ("b8_report", "judge", JUDGE_PROMPT_VERSION),
        ("b8_report", "text", NARRATIVE_PROMPT_VERSION),
    ]
    assert {c["data_class"] for c in result.metrics["model_calls"]} == {expected}


def test_a_swapped_figure_passes_the_fact_check_but_reaches_the_judge(setup, tmp_path):
    """The deterministic check sees only printed values; a rewrite that swaps two placeholders keeps
    every value cited, so it is the judge's job (OD-66)."""

    def swap(t: dict[str, str]) -> dict[str, str]:
        s = t["summary"]
        a, b = ALIAS.findall(s)[:2]
        return {"summary": s.replace(a, "{X}").replace(b, a).replace("{X}", b)}

    fake = FakeModel(swap)
    result, _ = run(setup, gateway(tmp_path, fake))
    assert result.metrics["fact_check_problems"] == [] and result.metrics["narrative"]["accepted"] == [
        "summary"
    ]
    assert len(fake.calls) == 2


def test_the_fact_check_runs_on_the_narrated_text(setup, tmp_path, monkeypatch):
    """If code ever put a wrong figure into the narrative, the deterministic check blocks the report."""
    real = narrative.unmask

    def faulty(text, m, values):
        out, cited = real(text, m, values)
        return out + " The bolts are 24 mm.", cited

    monkeypatch.setattr(narrative, "unmask", faulty)
    result, _ = run(setup, gateway(tmp_path, FakeModel()))
    assert result.status == "failed"
    assert [f.code for f in result.flags][:1] == ["FACT_CHECK_FAILED"]
    assert result.metrics["fact_check_problems"] == [
        "section summary: number 24 is not a cited Run Store value"
    ]
    assert {a.kind for a in result.outputs} == {"report"}  # no DOCX or PDF
