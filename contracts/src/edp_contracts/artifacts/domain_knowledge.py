"""``domain_knowledge`` artifact, schema v0.1 (added 2026-12-15, floor-plan stage D5, OD-88).

The domain pack's rule base as it applies to one plan. The pack's ``knowledge.json`` says what each rule
and setting means, its unit, what it applies to and why, which room types are private, wet or need
daylight, and which relations between its files must hold; the values themselves stay in the pack's other
files. This artifact resolves all of that for a run:

- ``rules``: one entry per rule (``min_area_m2.bedroom``, ``access.reachable``), with its value and the
  parts of this plan it applies to. ``clause`` stays empty until a building code is chosen (OD-80);
  ``reference`` is a source a value was compared with, not a code adopted.
- ``settings``: every value in the pack's files with its unit, meaning and the stages that use it.
- ``relations``: what must hold between files (a drawn door at least the least door width), each worked
  out on the values.
- ``issues``: a value nothing describes, a description of a value that is not there, a unit that does
  not match a key's name, a room type the vocabulary does not know, a relation that does not hold.
"""

from typing import Any

from pydantic import BaseModel

from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"


class PackFile(BaseModel):
    file: str
    sha256: str


class CodeStatus(BaseModel):
    name: str | None = None
    status: str
    decision: str | None = None
    note: str = ""


class RoomTypeInfo(BaseModel):
    type: str
    name: str
    habitable: bool
    private: bool
    wet: bool
    daylight: str  # "window", "small window" or "none"
    rules: list[str] = []  # rules that apply to rooms of this type


class KnowledgeRule(BaseModel):
    id: str  # e.g. "min_area_m2.bedroom", "access.reachable"
    family: str  # e.g. "min_area_m2"
    title: str
    category: str  # space, access, daylight, services
    applies_to: str  # room, door, entrance, level
    room_type: str | None = None
    quantity: str
    unit: str | None = None
    comparison: str  # ">=", "exists"
    value: float | None = None
    why: str
    clause: str | None = None
    reference: str | None = None
    parts: list[str] = []  # the components of this plan it applies to
    source: SourceLocator | None = None  # where its value is


class Setting(BaseModel):
    at: str  # "layout.json:settings.door_width"
    value: Any = None
    unit: str
    means: str
    used_by: list[str] = []
    reference: str | None = None
    source: SourceLocator | None = None


class Relation(BaseModel):
    id: str
    statement: str  # the relation with its values, e.g. "900 ≥ 800"
    expression: str
    holds: bool | None = None  # None when a value is missing
    why: str
    detail: str = ""


class KnowledgeIssue(BaseModel):
    code: str
    message: str
    at: str | None = None


class DomainKnowledge(BaseModel):
    schema_version: str = SCHEMA_VERSION
    plan_uri: str | None = None
    pack: str
    illustrative: bool = True
    files: list[PackFile] = []
    code: CodeStatus
    room_types: list[RoomTypeInfo] = []
    rules: list[KnowledgeRule] = []
    settings: list[Setting] = []
    relations: list[Relation] = []
    issues: list[KnowledgeIssue] = []
    sources: list[SourceLocator] = []
