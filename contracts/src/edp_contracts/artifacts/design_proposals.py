"""``design_proposals`` artifact, schema v0.1 (added 2026-12-16, floor-plan stage D7, OD-90).

AI proposes, the engine disposes. Changes to a designed floor plan are *proposed* by the model, by the
engine's own rules or by the person, each as a list of edits to the design brief in a small fixed grammar
(``edp_floorplan.proposals``). The engine, which is deterministic, disposes of every proposal the same way:

- **validates** it: every edit can be read and names something in the brief, it leaves alone what the person
  fixed, and the layout can lay it out;
- **verifies** it: the whole analysis of stages B and D1 to D6 on the plan it gives (rules, slabs, load path,
  routes, build order, design intent, rule base, requirements, cross-checks), compared with the current plan
  measure by measure;
- **disposes** of it: *approved* (better on something, worse on nothing), *referred* to the person (a trade:
  better on some measures, worse on others) or *rejected*, with the rule that rejected it.

The same brief, pack, fixed values and proposals always give the same dispositions (``digest``). Nothing is
applied until the person accepts it; an accepted change is a new run, checked like any other.
"""

from typing import Literal

from pydantic import BaseModel

from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"

ProposalSource = Literal["engine", "model", "person"]
Decision = Literal["approved", "referred", "rejected"]
Effect = Literal["better", "worse", "same"]
Tier = Literal["must", "should", "cost"]


class Measure(BaseModel):
    """One measure of the whole design. ``must`` measures are pass or fail, ``should`` measures are what the
    brief and rules ask for, ``cost`` measures are what the design costs to build."""

    key: str
    label: str
    unit: str
    tier: Tier
    better: Literal["lower", "higher"]
    value: float | None = None


class Delta(BaseModel):
    key: str
    label: str
    unit: str
    tier: Tier
    before: float | None
    after: float | None
    effect: Effect


class Finding(BaseModel):
    """Something about the current design a proposal could address."""

    code: str  # e.g. RULE_FAILED, TARGET_AREA_NOT_MET, UNASSIGNED_SPACE, REQUIREMENT_NOT_MET
    message: str
    parts: list[str] = []  # brief keys, e.g. "room:Bedroom 2@1", "footprint"


class Proposal(BaseModel):
    id: str  # the edits joined: the same edits are the same proposal, whoever proposed them
    source: ProposalSource
    title: str
    why: str = ""
    edits: list[str]  # e.g. "footprint.width:+0.5", "room:Kitchen@0.area:=12", "entrance:=south"
    addresses: list[str] = []  # finding codes it was made for
    cites: list[str] = []  # what it stands on: finding codes, rule families, intent and requirement ids


class Disposition(BaseModel):
    proposal: Proposal
    decision: Decision
    reasons: list[str] = []  # why rejected, or what the person must weigh
    rule: str | None = None  # the disposal rule that decided it, e.g. "R3 layout"
    validated: bool = False
    verified: bool = False
    changes: list[str] = []  # the edits in plain words
    deltas: list[Delta] = []
    gains: list[str] = []
    costs: list[str] = []
    rank: int | None = None  # among the proposals not rejected, 1 first
    dominated_by: str | None = None  # another proposal better or as good on every measure
    reach: dict[str, int] = {}  # parts of the component graph it changes, by kind
    stated_changed: list[str] = []  # what the person asked for at the start that it changes
    brief: dict | None = None  # the brief after the edits, when it could be made


class PathStep(BaseModel):
    edit: str
    change: str  # the edit in plain words
    values: list[float | None] = []  # the design's measures after this step, in the order of ``measures``


class Path(BaseModel):
    """A sequence of edits found by looking ahead (foresight): each step taken on the plan the one before
    gave. The disposition is the whole path against the current design."""

    edits: list[str]
    steps: list[PathStep]
    disposition: Disposition


class Foresight(BaseModel):
    depth: int
    beam: int
    explored: int  # plans laid out and measured
    pruned: int  # edit sequences dropped: refused, already seen, or out of the beam
    paths: list[Path] = []


class Origin(BaseModel):
    """What the person asked for at the start of the project: the first design run of this line."""

    run_id: str
    request: str
    intents: int  # intents the first plan held
    brief_sha256: str
    stated: list[str] = []  # brief keys the person gave (every key the first brief does not list as assumed)


class DesignProposals(BaseModel):
    schema_version: str = SCHEMA_VERSION
    run_id: str  # the design run the proposals change
    brief_sha256: str
    pack: str
    locked: list[str] = []  # brief keys the person fixed
    set_aside: list[str] = []  # proposal ids the person set aside
    chosen: list[str] = []  # edits the person has taken so far, applied before the proposals
    measures: list[Measure] = []  # the current design (with the chosen edits)
    findings: list[Finding] = []
    chosen_disposition: Disposition | None = None  # the chosen edits against the current design
    origin: Origin | None = None
    foresight: Foresight | None = None
    dispositions: list[Disposition] = []
    policy: list[str] = []  # the disposal rules, in words
    digest: str = ""  # sha256 of the inputs and dispositions: the same inputs give the same digest
    sources: list[SourceLocator] = []
