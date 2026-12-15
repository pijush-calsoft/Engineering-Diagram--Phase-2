"""``design_intent`` artifact, schema v0.1 (added 2026-12-14, floor-plan stage D4, OD-87).

Why each part of a floor plan is as it is, kept as constraints that are checked again on every change.

An **intent** says what must stay true (``statement``), why (``why``), where that came from (``origin``:
the person's brief, a rule of the pack, or the plan as it stands, kept unless a change says otherwise) and
a ``check`` that can be run on any later plan. Checks name parts by what a person would call them (a room's
name and storey, the rooms a door joins, a wall's line) rather than by element ids, which a new layout may
renumber, so an intent from one run can be checked on the next.

On a change (a design-chat turn starts a new run from the one before), the new run checks the previous
run's intents on the new plan: ``changes`` says for each whether it was **kept**, **broken**, changed or
dropped **by the request** (the brief now asks for something else), or is **gone** (what it was about is no
longer there); intents the new plan adds are **new**. A broken intent stops the run for a person to look at.
"""

from typing import Literal

from pydantic import BaseModel

from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"

IntentKind = Literal["requirement", "rule", "function", "structure"]
Origin = Literal["brief", "pack", "plan"]
Status = Literal["holds", "broken", "unchecked"]
Verdict = Literal["kept", "broken", "changed_by_request", "dropped_by_request", "gone", "new"]


class IntentCheck(BaseModel):
    type: str  # e.g. "room_area", "room_min_width", "door_width", "daylight", "reachable", "wall_over_wall"
    params: dict = {}


class Intent(BaseModel):
    id: str  # stable across runs, e.g. "area:Bedroom 1@0", "support:1:(4000,0)-(4000,9700)"
    kind: IntentKind
    origin: Origin
    statement: str  # what must stay true, in plain words
    why: str  # the reason, in plain words
    parts: list[str] = []  # the component ids it is about in this plan
    check: IntentCheck
    status: Status
    expected: str = ""
    measured: str = ""
    source: SourceLocator | None = None  # the brief row or pack setting it comes from


class IntentChange(BaseModel):
    intent: str
    statement: str
    verdict: Verdict
    before: str = ""  # measured on the previous plan
    after: str = ""  # measured on this plan
    note: str = ""


class DesignIntent(BaseModel):
    schema_version: str = SCHEMA_VERSION
    plan_uri: str | None = None
    previous_uri: str | None = None  # the previous run's design_intent, when this run is a change
    intents: list[Intent] = []
    changes: list[IntentChange] = []
    sources: list[SourceLocator] = []
