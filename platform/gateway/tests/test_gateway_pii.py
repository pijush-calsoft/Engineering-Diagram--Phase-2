"""Presidio redaction for client data (ADR-0013): real Presidio and spaCy model, fake backend, no network."""

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from edp_gateway import CompletionRequest, Gateway, GatewayConfig, PiiRedactionUnavailable
from edp_gateway.backend import EmbeddingReply, Reply
from edp_gateway.pii import PRESIDIO_ENTITIES, PresidioRedactor
from edp_gateway.redact import Redaction
from edp_gateway.usage import UsageLog

# Engineering text that Presidio's other default entities or smaller spaCy models mistake for
# PII (measured, ADR-0013); with the chosen entities and model it must pass through unchanged.
ENGINEERING = (
    "BASE PLATE 300 X 300 X 20, MATERIAL S355JR, 4 HOLES DIA 22 ON PCD 210\n"
    "GENERAL TOLERANCE ISO 2768-mK\nALL DIMENSIONS IN MM\nMATERIAL ASTM A36, 6061-T6\n"
    "DWG NO EDP-BP-0004 REV B, SCALE 1:10, WELDS PER AWS D1.1, +0.1/-0.0, 4X 6.5 THRU, R10\n"
    "Finish: hot dip galvanise to EN ISO 1461. Anchor bolts M20 grade 8.8."
)


class FakeBackend:
    def __init__(self, fail_with: Exception | None = None):
        self.calls: list[dict[str, Any]] = []
        self.fail_with = fail_with

    def complete(self, model: str, messages: list[dict[str, Any]], **options: Any) -> Reply:
        self.calls.append({"messages": messages})
        if self.fail_with:
            raise self.fail_with
        return Reply("{}", model, 10, 2, 0.01, "test")

    def embed(self, model: str, texts: list[str], **options: Any) -> EmbeddingReply:
        self.calls.append({"texts": texts})
        return EmbeddingReply([[0.0] for _ in texts], model, 5, 0.01, "test")


class SpyPii:
    def __init__(self) -> None:
        self.seen: list[str] = []

    def __call__(self, text: str) -> Redaction:
        self.seen.append(text)
        return Redaction(text=text)


def config(tmp_path: Path) -> GatewayConfig:
    return GatewayConfig(
        api_key="test-key",
        provider="openai",
        models={"text": "m-text"},
        embedding_model="m-embed",
        budget_usd=None,
        redact_terms=("Acme Industries",),
        timeout_s=None,
        max_retries=None,
        data_dir=tmp_path,
    )


def request(**over: Any) -> CompletionRequest:
    base: dict[str, Any] = dict(
        service="test", role="text", instructions="Read the note.", prompt_version="t-1", data_class="client"
    )
    return CompletionRequest(**(base | over))


def test_presidio_removes_names_for_client_data_and_logs_counts_not_values(tmp_path):
    fake = FakeBackend()
    gw = Gateway(config(tmp_path), backend=fake)
    note = "Please review with Maria Garcia before release.\nAcme Industries bracket, HOLE 6.5 THRU 4X"
    res = gw.complete(request(inputs=[note], user="Ask Rahul Mehta about the weld size"))
    sent = json.dumps(fake.calls[0]["messages"])
    for secret in ("Maria", "Garcia", "Rahul", "Mehta", "Acme"):
        assert secret not in sent
    assert "[REDACTED:PERSON]" in sent and "HOLE 6.5 THRU 4X" in sent
    (row,) = gw.usage.calls()
    assert json.loads(row["redactions"]) == {"presidio:PERSON": 2, "term": 1}
    assert row["pii_ms"] is not None and row["pii_ms"] > 0
    assert any(f.code == "REDACTED" and "presidio:PERSON" in f.message for f in res.flags)
    raw = (tmp_path / "gateway" / "usage.sqlite").read_bytes()
    assert b"Garcia" not in raw and b"Mehta" not in raw


def test_presidio_leaves_engineering_text_unchanged():
    assert PresidioRedactor()(ENGINEERING).text == ENGINEERING
    # en_core_web_sm tagged "TOLERANCE ISO" here as a person, and "mm", "kN", "{c7" in block 8's
    # masked report text (ADR-0013); the chosen model must not.
    run_on = "ALL DIMENSIONS IN MM. GENERAL TOLERANCE ISO 2768-mK. MATERIAL ASTM A36, 6061-T6"
    masked = (
        "peak stress {c1} MPa at x {c8}, y {c9}, z {c10} mm; uncertainty band {c6} to {c7} mm per kN. Hold"
    )
    assert PresidioRedactor()(run_on).text == run_on
    assert PresidioRedactor()(masked).text == masked


def test_known_limit_cited_method_authors_are_redacted_but_numbers_stay():
    r = PresidioRedactor()("Sensitivity of margin (SALib Sobol (Saltelli) indices): thickness 0.71")
    assert r.kinds == {"presidio:PERSON": 2} and r.text.endswith("thickness 0.71")


def test_presidio_finds_email_and_phone_without_a_label():
    r = PresidioRedactor()("send to jo.doe@example.org or 020 7946 0958")
    assert "example.org" not in r.text and "7946" not in r.text
    assert set(r.kinds) <= {f"presidio:{e}" for e in PRESIDIO_ENTITIES}


def test_presidio_runs_only_for_client_data(tmp_path):
    spy = SpyPii()
    gw = Gateway(config(tmp_path), backend=FakeBackend(), pii=spy)
    gw.complete(request(data_class="synthetic", inputs=["x"]))
    gw.complete(request(data_class="internal", inputs=["x"]))
    assert spy.seen == []
    assert [r["pii_ms"] for r in gw.usage.calls()] == [None, None]
    gw.complete(request(inputs=["Acme Industries note"], user="q"))
    assert spy.seen == ["Read the note.", "[REDACTED:term] note", "q"]  # after the deterministic rules


def test_presidio_applies_to_client_embeddings(tmp_path):
    fake = FakeBackend()
    gw = Gateway(config(tmp_path), backend=fake)
    gw.embed("b3", ["drawing for review with Maria Garcia", "hole 6 mm"], data_class="client")
    assert fake.calls[0]["texts"] == ["drawing for review with [REDACTED:PERSON]", "hole 6 mm"]


def test_client_call_is_refused_when_presidio_cannot_load(tmp_path):
    fake = FakeBackend()
    gw = Gateway(config(tmp_path), backend=fake, pii=PresidioRedactor(model="no_such_spacy_model"))
    with pytest.raises(PiiRedactionUnavailable):
        gw.complete(request(inputs=["note"]))
    assert fake.calls == []
    (row,) = gw.usage.calls()
    assert row["status"] == "refused" and "withheld" in row["error"]
    gw.complete(request(data_class="synthetic"))  # synthetic data does not need Presidio
    assert len(fake.calls) == 1


def test_client_error_message_is_redacted_before_it_is_logged(tmp_path):
    gw = Gateway(config(tmp_path), backend=FakeBackend(fail_with=RuntimeError("bad input from Maria Garcia")))
    with pytest.raises(RuntimeError):
        gw.complete(request(inputs=["note"]))
    (row,) = gw.usage.calls()
    assert row["status"] == "error" and "Garcia" not in row["error"] and "[REDACTED:PERSON]" in row["error"]


def test_usage_log_from_before_pii_ms_gains_the_column(tmp_path):
    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE calls (call_id TEXT PRIMARY KEY, ts TEXT NOT NULL, service TEXT NOT NULL, run_id TEXT,"
        " kind TEXT NOT NULL, role TEXT NOT NULL, model TEXT, prompt_version TEXT, data_class TEXT NOT NULL,"
        " status TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, cost_source TEXT,"
        " latency_ms INTEGER, redactions TEXT NOT NULL, flags TEXT NOT NULL, prompt_sha256 TEXT, error TEXT)"
    )
    db.execute(
        "INSERT INTO calls (call_id, ts, service, kind, role, data_class, status, redactions, flags)"
        " VALUES ('a', 't', 's', 'completion', 'text', 'synthetic', 'ok', '{}', '[]')"
    )
    db.commit()
    db.close()
    log = UsageLog(path)
    gw = Gateway(config(tmp_path), backend=FakeBackend(), usage=log, pii=SpyPii())
    gw.complete(request())
    rows = {r["call_id"]: r for r in log.calls()}
    assert len(rows) == 2 and rows.pop("a")["pii_ms"] is None
    assert next(iter(rows.values()))["pii_ms"] is not None


def test_an_unknown_data_class_is_screened_not_skipped(tmp_path):
    """embed() takes data_class as a plain argument; a misspelt class must fail closed."""
    spy = SpyPii()
    gw = Gateway(config(tmp_path), backend=FakeBackend(), pii=spy)
    gw.embed("b3", ["note"], data_class="Client")  # type: ignore[arg-type]
    assert spy.seen == ["note"]


def test_a_screening_failure_on_the_error_message_keeps_the_original_error(tmp_path):
    class Broken:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(self, text: str) -> Redaction:
            self.calls += 1
            if self.calls > 1:  # the prompt passes; screening the error message fails
                raise RuntimeError("analyzer crashed")
            return Redaction(text=text)

    gw = Gateway(config(tmp_path), backend=FakeBackend(fail_with=ValueError("bad input")), pii=Broken())
    with pytest.raises(ValueError, match="bad input"):
        gw.complete(request())
    (row,) = gw.usage.calls()
    assert row["error"] == "ValueError (message withheld: PII redaction unavailable)"
