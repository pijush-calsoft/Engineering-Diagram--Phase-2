"""``building_graph`` artifact, schema v0.1 (added 2026-12-14, floor-plan stage D1, OD-84).

A floor plan as components and the links between them. The ``floor_plan`` lists walls, openings, rooms
and slabs side by side; this graph says what each one is part of and how it is tied to the others, so
later stages can follow dependencies, flows and a build order through it.

**Containment** (``Component.parent``, a tree): the building holds its levels and the outside; a level
holds its walls, rooms and the slab it stands on; a wall holds its solid segments and the openings it
hosts. The roof slab belongs to the building. Each component's parent is also written as a ``contains``
link, so the tree can be walked as a graph.

**Links** (``Link.relation``):

- ``contains``: whole to part (the tree above).
- ``bounds``: wall to the room (or the outside) on one of its faces.
- ``hosts``: wall to an opening in it.
- ``connects``: door to each room (or the outside) it joins.
- ``lights``: window to the room it lights.
- ``adjoins``: room to room across a wall they share (``attributes.walls``), written once per pair.
- ``opens_to``: room to room with no wall or door between them (open plan, a stair drawn as UP / DN).
- ``joins``: wall to wall where they meet (``attributes.kind``: ``corner``, ``tee``, ``cross``, or ``inline``
  for one wall drawn in two pieces; ``attributes.at``: the point).
- ``rests_on``: slab to the wall below that carries it, and level to the level below.
- ``covers``: slab to the room below it.
- ``rises_to``: stair room to the stair room on the level above.

Every component carries the source locators of the plan element it comes from (plan principle 1);
``element`` names that element in the ``floor_plan`` (or is empty for the building, the outside and the
levels' own nodes). ``issues`` lists what the builder found inconsistent in the plan, in plain words.
"""

from typing import Literal

from pydantic import BaseModel

from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"

ComponentKind = Literal["building", "outside", "level", "room", "wall", "wall_segment", "opening", "slab"]
Relation = Literal[
    "contains",
    "bounds",
    "hosts",
    "connects",
    "lights",
    "adjoins",
    "opens_to",
    "joins",
    "rests_on",
    "covers",
    "rises_to",
]


class Component(BaseModel):
    id: str
    kind: ComponentKind
    name: str  # in plain words, e.g. "Bedroom 1", "Wall W3", "Door D2"
    level: int | None = None  # storey index; None for the building, the outside and the roof slab
    parent: str | None = None  # the component this is part of; None only for the building
    element: str | None = None  # the floor_plan element id it comes from
    attributes: dict = {}  # sizes in mm and m2, kind of opening, room type, exterior, ...
    sources: list[SourceLocator] = []


class Link(BaseModel):
    source: str
    target: str
    relation: Relation
    attributes: dict = {}


class GraphIssue(BaseModel):
    code: str  # e.g. "OPENING_OFF_WALL", "ROOM_UNBOUNDED"
    component: str
    message: str


class BuildingGraph(BaseModel):
    schema_version: str = SCHEMA_VERSION
    plan_uri: str | None = None
    components: list[Component]
    links: list[Link]
    issues: list[GraphIssue] = []
