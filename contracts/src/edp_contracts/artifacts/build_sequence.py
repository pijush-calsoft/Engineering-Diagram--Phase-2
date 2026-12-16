"""``build_sequence`` artifact, schema v0.1 (added 2026-12-14, floor-plan stage D3, OD-86).

The order a floor plan is designed in and the order it is built in, worked out from its ``building_graph``
(stage D1), its ``building_flows`` (stage D2) and the pack's ``sequence.json``.

**Build order.** One task per part to build: setting out, each foundation, the ground slab, each wall,
column, beam and lintel, each slab above, each door and window fitted, each room fitted out. A task comes
**after** what holds the part up (every load transfer of D2, read the other way: what carries a load is
built before what it carries) and after the site conventions the pack names (the ground slab after the
foundations; upper walls on their floor slab; a slab after the lintels in the walls under it; doors and
windows once the roof is on; a room fitted out once it is closed in). Each ``after`` link says why.
``step`` is the task's place in the order (tasks with the same step can go on together); ``stage`` groups
tasks the way a site programme does. Durations come from illustrative pack rates and quantities; the
schedule assumes a crew for every task that can start (no resource levelling), with a curing wait before
anything is built on a new slab. ``critical`` marks the tasks with no float: delay one and the end moves.

**Design order.** The conventional design phases (spaces, enclosure, openings, floors and roof, load
path, foundations), the components each phase decides, and the **loops**: dependencies that run from a
later phase back to an earlier one (a slab's load reaching the walls designed before it), so the earlier
phase has to be checked again once the later one is fixed.
"""

from typing import Literal

from pydantic import BaseModel

from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"

TaskKind = Literal[
    "set_out",
    "foundation",
    "ground_slab",
    "wall",
    "column",
    "beam",
    "lintel",
    "slab",
    "opening",
    "fit_out",
]


class After(BaseModel):
    task: str  # the task that must finish first
    reason: str  # in plain words
    kind: Literal["support", "convention"]  # from the load path, or a site convention from the pack
    lag_days: float = 0.0  # a wait after it finishes (curing)


class BuildTask(BaseModel):
    id: str  # "T." + the part's id, e.g. "T.L0.W3", "T.B1", "T.F.L0.W1"
    kind: TaskKind
    name: str
    part: str | None = None  # the component or inferred member it builds (None: setting out)
    level: int | None = None
    stage: str  # the stage id it belongs to
    step: int  # 1 for what can start first; a task's step is one more than its latest predecessor's
    after: list[After] = []
    quantity: float | None = None
    unit: str | None = None  # "m", "m2", "no."
    duration_days: float
    start_day: float
    finish_day: float
    float_days: float
    critical: bool


class Stage(BaseModel):
    id: str
    name: str
    order: int
    tasks: int
    start_day: float
    finish_day: float


class DesignPhase(BaseModel):
    id: str
    name: str
    order: int
    decides: str  # what the phase fixes, in plain words
    components: list[str]


class DesignLoop(BaseModel):
    """Dependencies from a later design phase back to an earlier one."""

    source_phase: str
    target_phase: str
    count: int
    kinds: list[str]
    example: str  # one dependency, in plain words
    meaning: str  # what has to be checked again


class SequenceIssue(BaseModel):
    code: str  # e.g. "ORDER_CYCLE", "STAGE_OUT_OF_ORDER"
    component: str
    message: str


class BuildSequence(BaseModel):
    schema_version: str = SCHEMA_VERSION
    plan_uri: str | None = None
    graph_uri: str | None = None
    flows_uri: str | None = None
    tasks: list[BuildTask] = []
    stages: list[Stage] = []
    total_days: float = 0.0
    critical_path: list[str] = []  # task ids, first to last
    design_phases: list[DesignPhase] = []
    design_loops: list[DesignLoop] = []
    issues: list[SequenceIssue] = []
    assumptions: list[str] = []
    sources: list[SourceLocator] = []
