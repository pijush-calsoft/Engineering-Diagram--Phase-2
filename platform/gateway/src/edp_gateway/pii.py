"""Presidio PII redaction for client data (plan §4.1: Presidio for "PII redaction on prompts and logs").

Runs after the deterministic rules in ``redact.py``, only for calls whose ``data_class`` is in
``PRESIDIO_DATA_CLASSES``. Synthetic data is generated and names nobody; whether ``internal``
data also needs Presidio is open (OD-78). Console uploads default to ``client``.

Starting choices, not plan values (OD-78, ADR-0013):

- spaCy model ``en_core_web_lg``, Presidio's NER for ``PERSON``. ``en_core_web_sm`` and
  ``en_core_web_md`` were measured first and rejected: on the masked report text that block 8
  sends, ``sm`` tagged ``mm``, ``kN`` and ``{c7`` as persons and broke the narrative; ``md``
  tagged ``ISO 2768-m``, ``AISI 304`` and ``ASME`` on the golden drawings. ``lg`` had no hit on
  the 104 golden drawings and kept every placeholder.
- Entities in ``PRESIDIO_ENTITIES``. Measured on the golden drawings, Presidio's other default
  entities hit engineering text: ``ORGANIZATION`` took the drawing-number prefix, ``LOCATION``
  took ``MM``, ``DATE_TIME`` took ``2768`` (ISO 2768), ``US_DRIVER_LICENSE`` took material
  grades such as ``A36``. They are left out.
- Presidio's own score threshold (none); a hit of any score is replaced.

The engine loads once per process, on the first client call, and is shared by every gateway.
If it cannot load, client calls are refused (fail closed), never sent unscreened.
"""

import logging
import threading
import time
from collections import Counter
from typing import Any

from edp_gateway.redact import Redaction

PRESIDIO_DATA_CLASSES = ("client",)
SPACY_MODEL = "en_core_web_lg"
PRESIDIO_ENTITIES = (
    "PERSON",
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "IP_ADDRESS",
    "CREDIT_CARD",
    "IBAN_CODE",
    "US_SSN",
)
KIND_PREFIX = "presidio:"  # redaction counts are keyed "presidio:<ENTITY>"; values are never kept


class PiiUnavailable(RuntimeError):
    """Presidio or its spaCy model could not be loaded."""


_lock = threading.Lock()
_engines: dict[str, tuple[Any, Any]] = {}


def _load(model: str) -> tuple[Any, Any]:
    with _lock:
        if model not in _engines:
            try:
                import spacy.util

                # Presidio downloads a missing spaCy model at run time; the gateway never does.
                # The model is a locked dependency (pyproject.toml, uv.lock).
                if not spacy.util.is_package(model):
                    raise PiiUnavailable(f"spaCy model {model!r} is not installed (run uv sync)")
                # Presidio warns once per unsupported-language recognizer and spaCy label; noise only.
                logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)
                from presidio_analyzer import AnalyzerEngine
                from presidio_analyzer.nlp_engine import NlpEngineProvider
                from presidio_anonymizer import AnonymizerEngine

                nlp = NlpEngineProvider(
                    nlp_configuration={
                        "nlp_engine_name": "spacy",
                        "models": [{"lang_code": "en", "model_name": model}],
                    }
                ).create_engine()
                analyzer = AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])
            except PiiUnavailable:
                raise
            except Exception as e:  # noqa: BLE001 - any load failure means no screening
                raise PiiUnavailable(
                    f"Presidio with spaCy model {model!r} could not load: {type(e).__name__}"
                ) from e
            _engines[model] = (analyzer, AnonymizerEngine())
        return _engines[model]


class PresidioRedactor:
    """Replaces Presidio hits with ``[REDACTED:<ENTITY>]``; counts by entity type."""

    def __init__(self, entities: tuple[str, ...] = PRESIDIO_ENTITIES, model: str = SPACY_MODEL):
        self.entities = entities
        self.model = model
        self.load_s: float | None = (
            None  # seconds the first load took in this process, when this instance loaded it
        )

    def load(self) -> None:
        if self.model not in _engines:
            started = time.perf_counter()
            _load(self.model)
            self.load_s = time.perf_counter() - started

    def __call__(self, text: str) -> Redaction:
        if not text.strip():
            return Redaction(text=text)
        self.load()
        analyzer, anonymizer = _load(self.model)
        from presidio_anonymizer.entities import OperatorConfig

        results = analyzer.analyze(text=text, language="en", entities=list(self.entities))
        if not results:
            return Redaction(text=text)
        operators = {e: OperatorConfig("replace", {"new_value": f"[REDACTED:{e}]"}) for e in self.entities}
        out = anonymizer.anonymize(text=text, analyzer_results=results, operators=operators)
        kinds: Counter[str] = Counter(f"{KIND_PREFIX}{item.entity_type}" for item in out.items)
        return Redaction(text=out.text, kinds=kinds)
