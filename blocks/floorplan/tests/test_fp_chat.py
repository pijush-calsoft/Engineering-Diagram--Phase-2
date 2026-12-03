import json
from collections import Counter
from typing import Any

from edp_contracts import SourceLocator
from edp_contracts.artifacts.floor_plan import PlanBrief
from edp_floorplan import LayoutError, Turn, design_turn, layout, load_layout
from edp_gateway import Gateway, GatewayConfig
from edp_gateway.backend import Reply
from edp_gateway.redact import Redaction

FLAT = {
    "name": "2-bed flat",
    "footprint_width_m": 12,
    "footprint_depth_m": 9,
    "rooms": [
        {"name": "Living", "type": "living", "area_m2": 22},
        {"name": "Kitchen", "type": "kitchen", "area_m2": 10},
        {"name": "Bedroom 1", "type": "bedroom", "area_m2": 13},
        {"name": "Bedroom 2", "type": "bedroom", "area_m2": 10},
        {"name": "Bathroom", "type": "bathroom", "area_m2": 5},
    ],
    "assumptions": ["footprint 12 x 9 m chosen to fit the rooms"],
}


class Scripted:
    """A model backend that answers with the given replies in turn and keeps what it was sent."""

    def __init__(self, *replies: dict) -> None:
        self.replies = list(replies)
        self.sent: list[list[dict[str, Any]]] = []
        self.options: list[dict[str, Any]] = []

    def complete(self, model: str, messages: list[dict[str, Any]], **options: Any) -> Reply:
        self.sent.append(messages)
        self.options.append(options)
        return Reply(json.dumps(self.replies.pop(0)), model, 100, 50, 0.001, "test")

    def embed(self, model: str, texts: list[str], **options: Any) -> Any:
        raise NotImplementedError


def gateway(tmp_path, backend: Scripted) -> Gateway:
    cfg = GatewayConfig(
        api_key="k",
        provider="openai",
        models={"text": "m"},
        embedding_model=None,
        budget_usd=None,
        redact_terms=(),
        timeout_s=None,
        max_retries=None,
        data_dir=tmp_path,
    )
    return Gateway(cfg, backend=backend, pii=lambda text: Redaction(text=text, kinds=Counter()))


def check(b: PlanBrief) -> list[str]:
    try:
        layout(b, load_layout(), SourceLocator(file_id="x", version="v", confidence=1.0))
    except LayoutError as exc:
        return exc.reasons
    return []


def parts(messages: list[dict[str, Any]]) -> list[str]:
    """The user turn's text parts: wrapped data first, the person's words last (edp_gateway)."""
    user = next(m for m in messages if m["role"] == "user")
    return [p["text"] for p in user["content"] if p["type"] == "text"]


def test_create_returns_a_brief_that_fits_with_its_assumptions(tmp_path):
    model = Scripted({"reply": "Here is a 2-bed flat.", "brief": FLAT, "changes": [], "questions": []})
    out = design_turn(gateway(tmp_path, model), "a 2-bed flat", None, [], "client", check)
    assert out.brief is not None and out.brief.name == "2-bed flat"
    assert out.brief.assumptions == ["footprint 12 x 9 m chosen to fit the rooms"]
    assert out.calls == 1 and out.cost_usd > 0
    # Structured output against the brief's schema; the person's words are the user turn.
    assert model.options[0]["response_format"]["json_schema"]["name"] == "DesignReply"
    assert parts(model.sent[0]) == ["a 2-bed flat"]


def test_edit_sends_the_current_brief_as_data_and_returns_the_changes(tmp_path):
    current = PlanBrief.model_validate(FLAT)
    edited = json.loads(json.dumps(FLAT))
    edited["rooms"][1]["width_m"] = 4.0
    model = Scripted(
        {"reply": "The kitchen is now 4 m wide.", "brief": edited, "changes": ["Kitchen width set to 4 m"]}
    )
    history = [Turn(role="person", text="a 2-bed flat"), Turn(role="assistant", text="Here is a 2-bed flat.")]
    gw = gateway(tmp_path, model)
    out = design_turn(gw, "make the kitchen 4 m wide", current, history, "client", check)
    assert out.changes == ["Kitchen width set to 4 m"]
    assert out.brief is not None and out.brief.rooms[1].width_m == 4.0
    data, words = parts(model.sent[0])
    assert "Current brief (JSON)" in data and '"Kitchen"' in data and "<data" in data
    assert "Earlier person turn" in data and words == "make the kitchen 4 m wide"


def test_a_refused_brief_goes_back_once_with_the_reasons(tmp_path):
    too_deep = dict(FLAT, footprint_depth_m=4)
    model = Scripted(
        {"reply": "Done.", "brief": too_deep},
        {"reply": "I made it 9 m deep so two rows fit.", "brief": FLAT, "changes": ["depth 9 m"]},
    )
    out = design_turn(gateway(tmp_path, model), "a 2-bed flat 4 m deep", None, [], "client", check)
    assert out.calls == 2 and out.brief is not None and out.brief.footprint_depth_m == 9
    second = parts(model.sent[1])[0]
    assert "could not lay out" in second and "deep" in second


def test_still_refused_after_the_retry_tells_the_person_and_runs_nothing(tmp_path):
    too_deep = dict(FLAT, footprint_depth_m=4)
    model = Scripted({"reply": "Done.", "brief": too_deep}, {"reply": "Still 4 m.", "brief": too_deep})
    out = design_turn(gateway(tmp_path, model), "4 m deep, no change", None, [], "client", check)
    assert out.brief is None and out.problems and "does not fit" in out.reply


def test_an_unclear_request_asks_instead_of_designing(tmp_path):
    model = Scripted({"reply": "How many bedrooms?", "brief": None, "questions": ["How many bedrooms?"]})
    out = design_turn(gateway(tmp_path, model), "a house", None, [], "client", check)
    assert out.brief is None and out.questions == ["How many bedrooms?"] and out.calls == 1
