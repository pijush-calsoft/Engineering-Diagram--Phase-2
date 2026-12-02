"""``floor_plan_brief`` and ``floor_plan`` artifacts, schema v0.1 (added 2026-12-02, OD-79).

Floor plans extend Release 1 beyond base plates (owner direction 2026-12-02). Neither the plan nor
the deck defines a floor-plan schema; this one is the platform's own (OD-79).

- ``floor_plan_brief``: the design programme a person asks for, in metres: the footprint, the
  storeys and the rooms with their target areas and optional fixed sizes and sides. The design
  chat writes it from the person's words through the Model Gateway; anything the person did not
  say is listed in ``assumptions``.
- ``floor_plan``: the laid-out plan in millimetres: levels, walls (centrelines), openings (doors
  and windows on a wall), rooms (polygons with net area) and slabs. It is general enough for a
  plan read from a drawing (Release 1 floor-plan phase C), not only a generated one.

Every element carries source locators (plan principle 1): the brief row it came from and the
domain-pack setting that sized it.
"""

from typing import Literal

from pydantic import BaseModel, Field

from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"

RoomType = Literal[
    "living",
    "kitchen",
    "dining",
    "bedroom",
    "bathroom",
    "wc",
    "study",
    "utility",
    "storage",
    "hall",
    "stair",
    "garage",
    "other",
]
Side = Literal["north", "south", "east", "west", "any"]


class RoomSpec(BaseModel):
    name: str = Field(description="Room name as the person would say it, e.g. 'Bedroom 2'")
    type: RoomType
    level: int = Field(0, ge=0, description="Storey index, 0 = ground floor")
    area_m2: float | None = Field(None, gt=0, description="Target net floor area in square metres")
    width_m: float | None = Field(None, gt=0, description="Fixed clear width along the row, if asked for")
    depth_m: float | None = Field(None, gt=0, description="Fixed clear depth, if asked for")
    side: Side = Field("any", description="Outside wall the room must face, only if the person asked")


class PlanBrief(BaseModel):
    schema_version: str = SCHEMA_VERSION
    name: str = Field(description="Short name of the design, e.g. '2-bed flat'")
    footprint_width_m: float = Field(gt=0, description="Outside width, west to east, in metres")
    footprint_depth_m: float = Field(gt=0, description="Outside depth, south to north, in metres")
    levels: int = Field(1, ge=1, le=4, description="Number of storeys")
    entrance_side: Side = Field("west", description="Outside wall with the entrance door")
    rooms: list[RoomSpec] = Field(min_length=1)
    assumptions: list[str] = Field(
        default_factory=list, description="Every value the person did not give, in plain words"
    )


Point = tuple[float, float]  # millimetres, x east, y north, origin at the south-west outside corner


class Level(BaseModel):
    index: int
    name: str
    elevation: float  # top of this level's floor slab, mm
    height: float  # floor to floor, mm
    sources: list[SourceLocator]


class Wall(BaseModel):
    id: str
    level: int
    start: Point  # centreline
    end: Point
    thickness: float
    height: float
    exterior: bool
    spaces: list[str] = []  # ids of the rooms on either side (one for an outside wall)
    sources: list[SourceLocator]


class Opening(BaseModel):
    id: str
    level: int
    wall: str
    kind: Literal["door", "entrance", "window"]
    offset: float  # from the wall's start to the opening's centre, along the wall, mm
    width: float
    height: float
    sill: float = 0.0  # above the floor, mm
    connects: list[str] = []  # room ids a door joins, or the room a window lights
    sources: list[SourceLocator]


class Room(BaseModel):
    id: str
    level: int
    name: str
    type: RoomType
    polygon: list[Point]  # net (clear) outline, counter-clockwise
    area_m2: float  # net area of the polygon
    target_area_m2: float | None = None
    sources: list[SourceLocator]


class Slab(BaseModel):
    id: str
    level: int  # the level it carries; level == number of levels is the roof
    polygon: list[Point]
    thickness: float
    top: float  # elevation of the top face, mm
    sources: list[SourceLocator]


class FloorPlan(BaseModel):
    schema_version: str = SCHEMA_VERSION
    name: str
    units: Literal["mm"] = "mm"
    footprint: tuple[float, float]  # outside width and depth, mm
    levels: list[Level]
    walls: list[Wall]
    openings: list[Opening]
    rooms: list[Room]
    slabs: list[Slab]
    brief_uri: str | None = None
    drawing_handles: dict[str, list[str]] = {}  # element id -> DXF entity handles in the plan drawing
