"""Block 8 envelope section, PDF output and the block's handling of block 7's envelope.

The envelopes here are built by hand from the contract (block 7 may not exist yet). Their numbers
are test inputs, not plan values.
"""

import copy
import hashlib
import io
import json
import re

import pypdfium2 as pdfium
import pytest
from docx import Document
from test_b8_report import documents

from edp_b8_report import InsightReport, RunStore, check, compose
from edp_b8_report.envelope import ACCEPTANCE, NOT_BUILT, SKIPPED, run_store_documents
from edp_b8_report.pdf_writer import to_pdf, to_typst, typst_str
from edp_contracts import Artifact, BlockRequest, SourceLocator
from edp_contracts.artifacts.envelope import (
    Boundary,
    DesignVariable,
    DoEPoint,
    Envelope,
    EnvelopePoint,
    Envelopes,
    Sensitivity,
    SurrogateFit,
)

LOC = SourceLocator(file_id="f", version="v", handle="LC-1", confidence=1.0)


def point(t: float, margin: float, role: str) -> DoEPoint:
    return DoEPoint(
        inputs={"thickness": t},
        outputs={"max_von_mises_MPa": 345.0 / margin, "allowable_MPa": 345.0, "margin": margin},
        solver_run_id=f"ccx-{t:g}",
        role=role,  # type: ignore[arg-type]
        model_version="m",
    )


def envelopes(holdout_error: float = 0.031, crossing: float | None = 13.62) -> dict:
    env = Envelope(
        load_case_id="LC-1",
        load_case_row=LOC,
        illustrative_load=True,
        variables=[DesignVariable(name="thickness", unit="mm", low=8.0, high=40.0, nominal=20.0)],
        doe_method="SciPy QMC Latin hypercube, 1 variable",
        points=[
            point(8.0, 0.41, "train"),
            point(16.0, 1.22, "train"),
            point(24.0, 2.31, "train"),
            point(40.0, 5.12, "train"),
            point(12.0, 0.81, "holdout"),
            point(30.0, 3.3, "holdout"),
            point(13.5, 0.985, "spot_check"),
            point(14.0, 1.04, "spot_check"),
        ],
        surrogate=SurrogateFit(
            method="scikit-learn GaussianProcessRegressor (Matern 2.5 + white)",
            target="log max_von_mises_MPa per kN",
            train_points=4,
            holdout_points=2,
            holdout_error=holdout_error,
            holdout_error_definition="maximum relative error of the margin",
            interval_level=0.9,
            interval_coverage=0.75,
            registry_uri="mlflow://runs/abc123",
            training_data_version="d" * 64,
        ),
        sensitivity=Sensitivity(
            method="SALib Sobol (Saltelli sampling) on the surrogate",
            output="margin",
            first_order={"thickness": 0.982},
            total_order={"thickness": 1.003},
            samples=1024,
        ),
        curve=[
            EnvelopePoint(
                inputs={"thickness": 13.62}, predicted_margin=1.0, margin_low=0.93, margin_high=1.07
            )
        ],
        boundaries=[
            Boundary(variable="thickness", threshold=1.0, value=crossing, value_low=13.1, value_high=14.3)
            if crossing is not None
            else Boundary(variable="thickness", threshold=1.0, note="margin stays above one in the range")
        ],
        assumptions=["thickness is the only design variable; 2 load levels"],
    )
    return Envelopes(envelopes=[env]).model_dump(mode="json")


def store_with(env: dict | None) -> RunStore:
    docs = documents()
    if env is not None:
        docs.update(run_store_documents(env))
    return RunStore(docs)


def section(report, key: str) -> str:
    return next(s.text for s in report.sections if s.key == key)


def test_envelope_section_cites_every_number_from_the_run_store():
    store = store_with(envelopes())
    report, identifiers, _ = compose("run-1", store)
    assert check(report, store, identifiers) == []
    text = section(report, "envelope")
    assert (
        "SciPy QMC Latin hypercube, 1 variable, 8 solver runs (4 training, 2 hold-out, 2 spot checks)" in text
    )
    assert "thickness from 8 to 40 mm (this run 20 mm)" in text
    assert "Hold-out error 0.031 (maximum relative error of the margin) against the AC-P5-02 target" in text
    assert "of at most 0.05: within the target." in text
    assert "observed coverage 0.75 on 4 hold-out and spot-check points" in text and "TBD-AC-5" in text
    assert "The predicted margin reaches 1 at thickness 13.6 mm, uncertainty band 13.1 to 14.3 mm." in text
    assert "thickness S1 0.982, ST 1" in text and "1024 samples" in text
    assert "thickness 13.5 mm: solver margin 0.985; thickness 14 mm: solver margin 1.04." in text
    assert "The load is illustrative" in text
    refs = {c.id: c.run_store_ref for c in report.claims}
    assert refs["env0.b0.value"] == "envelope:/envelopes/0/boundaries/0/value"
    assert refs["target.holdout_error"] == "acceptance:/AC-P5-02/holdout_error_max"
    assert refs["env0.n_spot_check"] == "envelope_counts:/envelopes/0/spot_check"
    assert refs["env0.sens.S10"] == "envelope:/envelopes/0/sensitivity/first_order/thickness"
    summary = section(report, "summary")
    assert summary.endswith(
        "The failure envelope for load case LC-1 puts the predicted margin at 1 at thickness 13.6 mm, "
        "uncertainty band 13.1 to 14.3 mm."
    )
    assert ACCEPTANCE["AC-P5-02"]["holdout_error_max"] == 0.05  # plan Phase 5 exit criteria (≤ 5 %)


def test_a_changed_envelope_value_blocks_the_report():
    env = envelopes()
    store = store_with(env)
    report, identifiers, _ = compose("run-1", store)
    changed = copy.deepcopy(env)
    changed["envelopes"][0]["boundaries"][0]["value"] = 15.0
    problems = check(report, store_with(changed), identifiers)
    assert any(p.startswith("env0.b0.value:") for p in problems)


def test_a_typed_number_in_the_envelope_section_blocks_the_report():
    store = store_with(envelopes())
    report, identifiers, _ = compose("run-1", store)
    env_section = next(s for s in report.sections if s.key == "envelope")
    env_section.text += " The band is 7 mm wide."
    assert check(report, store, identifiers) == ["section envelope: number 7 is not a cited Run Store value"]


def test_hold_out_error_above_target_is_flagged_in_the_text():
    store = store_with(envelopes(holdout_error=0.08))
    report, identifiers, _ = compose("run-1", store)
    assert check(report, store, identifiers) == []
    assert "above the target." in section(report, "envelope")
    assert "hold-out error is above the AC-P5-02 target" in section(report, "flags")


def test_no_crossing_gives_no_summary_sentence():
    store = store_with(envelopes(crossing=None))
    report, identifiers, _ = compose("run-1", store)
    assert check(report, store, identifiers) == []
    assert "does not reach 1 for thickness in the range studied. Margin stays above one" in section(
        report, "envelope"
    )
    assert "failure envelope" not in section(report, "summary")


def test_without_an_envelope_the_section_keeps_todays_text():
    store = store_with(None)
    report, identifiers, _ = compose("run-1", store)
    assert check(report, store, identifiers) == []
    assert section(report, "envelope") == NOT_BUILT
    assert section(report, "envelope").startswith("Not computed: ")


def test_typst_strings_are_escaped():
    assert typst_str('a "b" \\ c\nd') == '"a \\"b\\" \\\\ c\\nd"'
    assert typst_str("x\x01") == '"x\\u{1}"'


def meta() -> dict:
    return {
        "part": "EDP-BP-#1 *[x]* $y$ @z <w>",
        "revision": "A",
        "grade": "S355JR",
        "governing": [],
        "overrides": {"thickness": 12.0},
        "domain_pack": "construction",
        "materials_sha256": "a" * 64,
        "load_cases_sha256": "b" * 64,
    }


def pdf_text(data: bytes) -> str:
    doc = pdfium.PdfDocument(data)
    text = " ".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    return re.sub(r"\s+", " ", text)


def test_pdf_holds_the_same_content_as_the_docx():
    store = store_with(envelopes())
    report, _, _ = compose("run-1", store)
    data = to_pdf(report, meta())
    assert data.startswith(b"%PDF")
    assert b"@preview" not in to_typst(report, meta()).encode()
    text = pdf_text(data)
    assert "Design insight report: EDP-BP-#1 *[x]* $y$ @z <w> rev A" in text  # printed, not markup
    assert "DRAFT: not signed off. An engineer must review and sign this report before it is used." in text
    assert "Changed from the drawing thickness 12 mm" in text
    for title in (
        "Summary",
        "Inputs",
        "Model",
        "Margins",
        "Failure envelope",
        "Flags",
        "Assumptions and limits",
    ):
        assert title in text
    for s in report.sections:
        assert re.sub(r"\s+", " ", s.text) in text
    assert "envelope:/envelopes/0/boundaries/0/value" in text  # claims table


# ---- the block -------------------------------------------------------------------------------


class MemoryStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, uri: str) -> bytes:
        return self.files[uri]

    def write(self, run_id: str, block: str, name: str, data: bytes) -> str:
        uri = f"mem://{run_id}/{block}/{name}"
        self.files[uri] = data
        return uri


def no_gateway(tmp_path, monkeypatch) -> None:
    """No model configuration reaches the block, whatever ``.env`` or environment the machine has."""
    monkeypatch.setenv("EDP_ENV_FILE", str(tmp_path / "absent.env"))
    for name in ("OPENAI_API_KEY", "EDP_LLM_MODEL_TEXT", "EDP_LLM_MODEL_JUDGE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def block_setup(tmp_path, monkeypatch):
    return make_setup(tmp_path, monkeypatch)


def make_setup(tmp_path, monkeypatch) -> tuple[MemoryStore, list[Artifact]]:
    """A store holding block 6's outputs and the domain pack they were solved with."""
    no_gateway(tmp_path, monkeypatch)
    docs = documents()
    pack = tmp_path / "packs" / "construction"
    pack.mkdir(parents=True)
    for name in ("materials", "load_cases"):
        raw = json.dumps(docs.get(name, {"materials": []})).encode()
        (pack / f"{name}.json").write_bytes(raw)
        docs["solver_runs"][f"{name}_sha256"] = hashlib.sha256(raw).hexdigest()
    monkeypatch.setenv("EDP_DOMAIN_PACKS", str(tmp_path / "packs"))
    store = MemoryStore()
    src = [LOC]
    inputs = []
    for kind in ("margins", "solver_runs", "design_graph"):
        store.files[f"mem://in/{kind}"] = json.dumps(docs[kind]).encode()
        inputs.append(Artifact(kind=kind, uri=f"mem://in/{kind}", schema_version="0.1.0", sources=src))
    store.files["mem://in/geometry"] = json.dumps({"title_block": docs["title_block"]}).encode()
    inputs.append(Artifact(kind="geometry", uri="mem://in/geometry", schema_version="0.1.0", sources=src))
    return store, inputs


def run(store, inputs, envelope: Artifact | None):
    req = BlockRequest(
        run_id="run-1",
        inputs=inputs + ([envelope] if envelope else []),
        params={"domain_pack": "construction"},
    )
    return InsightReport(store).run(req)


def test_block_writes_docx_and_pdf_with_an_envelope(block_setup):
    store, inputs = block_setup
    store.files["mem://in/envelope"] = json.dumps(envelopes()).encode()
    env = Artifact(kind="envelope", uri="mem://in/envelope", schema_version="0.1.0", sources=[LOC])
    result = run(store, inputs, env)
    assert result.status == "needs_review", result.flags
    assert [f.code for f in result.flags] == ["SIGN_OFF_REQUIRED"]
    kinds = {a.kind: a.uri for a in result.outputs}
    assert set(kinds) == {"report", "docx", "pdf"}
    assert all(a.sources for a in result.outputs)
    pdf = store.read(kinds["pdf"])
    assert pdf.startswith(b"%PDF") and "uncertainty band 13.1 to 14.3 mm" in pdf_text(pdf)
    docx = "\n".join(p.text for p in Document(io.BytesIO(store.read(kinds["docx"]))).paragraphs)
    assert "uncertainty band 13.1 to 14.3 mm" in docx


@pytest.mark.parametrize(
    ("uri", "text"),
    [("skipped://run-1/b7_surrogate/envelope", SKIPPED), ("stub://run-1/b7_surrogate/envelope", NOT_BUILT)],
)
def test_a_placeholder_envelope_does_not_skip_the_report(block_setup, uri, text):
    store, inputs = block_setup
    env = Artifact(kind="envelope", uri=uri, schema_version="skipped", sources=[LOC])
    result = run(store, inputs, env)
    assert result.status == "needs_review" and [f.code for f in result.flags] == ["SIGN_OFF_REQUIRED"]
    kinds = {a.kind: a.uri for a in result.outputs}
    report = json.loads(store.read(kinds["report"]))
    assert next(s["text"] for s in report["sections"] if s["key"] == "envelope") == text
    assert store.read(kinds["pdf"]).startswith(b"%PDF")


def test_a_placeholder_core_input_still_skips_the_report(block_setup):
    store, inputs = block_setup
    inputs[0] = inputs[0].model_copy(update={"uri": "skipped://run-1/b6_solvers/margins"})
    result = run(store, inputs, None)
    assert result.status == "ok" and [f.code for f in result.flags] == ["SKIPPED"]
    assert {a.kind for a in result.outputs} == {"report", "docx", "pdf"}


def test_a_malformed_envelope_blocks_the_report(block_setup):
    store, inputs = block_setup
    store.files["mem://in/envelope"] = b'{"envelopes": [{"load_case_id": 3}]}'
    env = Artifact(kind="envelope", uri="mem://in/envelope", schema_version="0.1.0", sources=[LOC])
    result = run(store, inputs, env)
    assert result.status == "failed" and [f.code for f in result.flags] == ["BAD_ENVELOPE"]
