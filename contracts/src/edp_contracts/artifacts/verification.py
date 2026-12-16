"""``verification`` artifact, schema v0.1 (added 2026-12-16, floor-plan stage D6, OD-89).

Whether a floor-plan run meets its requirements, on the evidence the run itself gives, and whether its
results agree with one another.

- ``requirements``: each requirement of the pack's ``requirements.json`` with its verdict on this run:
  **met** (all its evidence passes), **not_met** (some does not), **not_evidenced** (the run gives none, e.g.
  a requirement checked by the validation suite rather than per run) or **not_applicable** (a requirement
  about changes, on a run that is not one). Each lists its evidence (rule results, slab panels, the load
  balance, build-order notes, intent changes, the rule base's relations, cross-checks) and the tests that
  verify it.
- ``cross_checks``: the run's artifacts recomputed against one another: the graph against the plan, every
  artifact about the same plan, areas against the rooms, the load balance, every part built once and after
  what it waits for, every rule result for every part its rule names, every intent's and rule's parts in
  the graph, every element traced to a source, the slab solver against the thin-plate solution. A
  cross-check that fails means the platform contradicts itself, and the run stops.
"""

from typing import Literal

from pydantic import BaseModel

from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"

Verdict = Literal["met", "not_met", "not_evidenced", "not_applicable"]


class Evidence(BaseModel):
    # rule, slab, load_balance, flow_issue, sequence_issue, intent_change, relation, knowledge_issue,
    # cross_check
    kind: str
    ref: str  # e.g. "min_area_m2.bedroom@L1.R2", "panel S1.P3", "ROOM_UNREACHABLE"
    passed: bool
    message: str


class RequirementResult(BaseModel):
    id: str
    kind: str  # design or platform
    level: str  # must or should
    statement: str
    verdict: Verdict
    evidence: list[Evidence] = []
    tests: list[str] = []
    validated_by: str | None = None
    note: str = ""


class CrossCheck(BaseModel):
    id: str
    statement: str
    passed: bool | None  # None: an artifact it needs is not in the run
    detail: str = ""
    checked: int = 0  # how many items it compared


class Verification(BaseModel):
    schema_version: str = SCHEMA_VERSION
    plan_uri: str | None = None
    requirements: list[RequirementResult] = []
    cross_checks: list[CrossCheck] = []
    summary: dict = {}
    sources: list[SourceLocator] = []
