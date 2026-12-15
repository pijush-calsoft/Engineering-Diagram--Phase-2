"""``building_flows`` artifact, schema v0.1 (added 2026-12-14, floor-plan stage D2, OD-85).

What flows through a floor plan, worked out from its ``building_graph`` and the pack settings:

**Load path.** Every slab panel (one per room under the slab) sends its load to the walls around the
room: one way, to the two long walls, when the room is at least ``one_way_ratio`` times longer than wide;
otherwise two ways, each wall taking the triangle or trapezoid in front of it. A room edge with no wall
gets a beam. Each wall sends its own weight and what it carries to the wall under it; a wall with too
little wall under it gets a beam, and a beam end with nothing under it gets a column, carried down to a
wall or a pad foundation. Ground-floor walls stand on strip foundations; the ground slab bears on the
ground. Every opening gets a lintel. Members the plan does not draw are **inferred**: ``members``, each
with the reason it was added. ``transfers`` lists every load hand-over and ``balance`` checks that what is
applied reaches the foundations.

**Circulation.** Walking routes from the entrance to every room, through doors, open links and stairs,
shortest by distance (room centre to door to room centre). Routes that must pass through a private room
and rooms that cannot be reached are listed in ``issues``.

**Dependencies.** ``dependencies``: if ``source`` changes, ``target`` has to be looked at again, and why
(``kind``). ``impact``: per component, everything a change to it reaches: its direct dependants, and
then every part further down its load path.

Loads are characteristic (all factors 1.0), in kN; the model is a first screen, not a design.
"""

from typing import Literal

from pydantic import BaseModel

from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"

Point = tuple[float, float]
MemberKind = Literal["strip_foundation", "pad_foundation", "beam", "column", "lintel"]
DependencyKind = Literal["geometry", "load", "support", "circulation", "daylight"]


class Member(BaseModel):
    """A structural member the plan does not draw, inferred from the load path."""

    id: str  # e.g. "F.L0.W1", "B1", "C1", "PF1", "L0.D2.LT"
    kind: MemberKind
    name: str
    level: int | None = None  # the storey it stands in (a beam: the storey under the floor it is in)
    points: list[Point]  # a line (two points) or a point (one)
    host: str | None = None  # the wall, slab or opening it belongs with
    reason: str  # why it was added, in plain words
    attributes: dict = {}  # length_mm, load_kN, kN_per_m, bearing_mm ...
    sources: list[SourceLocator] = []


class PanelLoad(BaseModel):
    """One slab panel: the part of a slab over one room."""

    slab: str
    room: str
    span: Literal["one_way", "two_way", "none"]  # none: an opening (a stair) or the ground slab
    area_m2: float
    q_kN_m2: float
    load_kN: float
    to: str  # "walls", "ground" or "none"


class ComponentLoad(BaseModel):
    component: str  # a wall, beam, column or foundation
    own_kN: float
    received_kN: float
    total_kN: float
    kN_per_m: float | None = None  # walls and strip foundations


class LoadTransfer(BaseModel):
    source: str
    target: str
    load_kN: float
    how: str  # e.g. "one-way span", "two-way span", "wall above", "beam end", "column", "foundation"


class LoadBalance(BaseModel):
    applied_kN: float  # wall self weight and slab panels above the ground
    foundations_kN: float  # what the foundations receive
    ground_slab_kN: float  # the ground slab, straight to the ground
    difference_kN: float


class Route(BaseModel):
    room: str
    spaces: list[str]  # from "outside" to the room
    doors: list[str]  # doors, entrances and stairs used, in order ("stair:" + rooms for a flight)
    distance_m: float
    through_private: list[str] = []  # private rooms on the way, when no route avoids them


class Dependency(BaseModel):
    source: str
    target: str
    kind: DependencyKind
    reason: str


class FlowIssue(BaseModel):
    code: str  # e.g. "ROOM_UNREACHABLE", "ROUTE_THROUGH_PRIVATE", "WALL_UNSUPPORTED"
    component: str
    message: str


class BuildingFlows(BaseModel):
    schema_version: str = SCHEMA_VERSION
    plan_uri: str | None = None
    graph_uri: str | None = None
    members: list[Member] = []
    panels: list[PanelLoad] = []
    loads: list[ComponentLoad] = []
    transfers: list[LoadTransfer] = []
    balance: LoadBalance
    routes: list[Route] = []
    door_use: dict[str, int] = {}  # door id: how many rooms' routes pass through it
    dependencies: list[Dependency] = []
    impact: dict[str, list[str]] = {}
    issues: list[FlowIssue] = []
    assumptions: list[str] = []  # what the model takes as given, in plain words
    sources: list[SourceLocator] = []  # the pack files the settings came from
