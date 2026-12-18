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
- ``plan_checks`` (phase B): room and layout rules from the domain pack applied to the plan, with its
  areas and quantities.
- ``slab_checks`` (phase B): the deflection of every floor and roof slab panel against its limit.

Every element carries source locators (plan principle 1): the brief row it came from and the
domain-pack setting that sized it.
"""

from typing import Literal

from pydantic import BaseModel, Field

from edp_contracts.block import SourceLocator

# 0.2.0 (2026-12-03, additive): FloorPlan.open_links; 0.3.0 (2026-12-16, additive): Slab.holes;
# 0.4.0 (2026-12-18, additive, stage D10): PlanBrief.footprint_cuts, RoomSpec.through and door_at,
# FloorPlan.outline.
SCHEMA_VERSION = "0.4.0"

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
Corner = Literal["north-east", "north-west", "south-east", "south-west"]


class RoomSpec(BaseModel):
    name: str = Field(description="Room name as the person would say it, e.g. 'Bedroom 2'")
    type: RoomType
    level: int = Field(0, ge=0, description="Storey index, 0 = ground floor")
    area_m2: float | None = Field(None, gt=0, description="Target net floor area in square metres")
    width_m: float | None = Field(None, gt=0, description="Fixed clear width along the row, if asked for")
    depth_m: float | None = Field(None, gt=0, description="Fixed clear depth, if asked for")
    side: Side = Field("any", description="Outside wall the room must face, only if the person asked")
    through: str | None = Field(
        None,
        description="Name of the room this one is entered through instead of the corridor, e.g. an en-suite "
        "through its bedroom; only if the person asks",
    )
    door_at: Literal["any", "middle", "end"] = Field(
        "any", description="Where the room's door goes along its wall: middle or near one end; only if asked"
    )


class FootprintCut(BaseModel):
    """A corner of the footprint's rectangle left out of the building (stage D10): an L-shaped plan."""

    corner: Corner
    width_m: float = Field(gt=0, description="West to east size of the part left out, in metres")
    depth_m: float = Field(gt=0, description="South to north size of the part left out, in metres")


class PlanBrief(BaseModel):
    schema_version: str = SCHEMA_VERSION
    name: str = Field(description="Short name of the design, e.g. '2-bed flat'")
    footprint_width_m: float = Field(gt=0, description="Outside width, west to east, in metres")
    footprint_depth_m: float = Field(gt=0, description="Outside depth, south to north, in metres")
    levels: int = Field(1, ge=1, le=4, description="Number of storeys")
    entrance_side: Side = Field("west", description="Outside wall with the entrance door")
    footprint_cuts: list[FootprintCut] = Field(
        default_factory=list,
        max_length=2,
        description="Corners left out of the footprint rectangle (an L-shaped plan); only if the person asks",
    )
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
    holes: list[list[Point]] = []  # openings through the slab, e.g. over a stair (stage D8, OD-91)
    thickness: float
    top: float  # elevation of the top face, mm
    sources: list[SourceLocator]


class FloorPlan(BaseModel):
    schema_version: str = SCHEMA_VERSION
    name: str
    units: Literal["mm"] = "mm"
    footprint: tuple[float, float]  # outside width and depth, mm (of the outline's bounding rectangle)
    # Schema 0.4.0 (additive): the outside outline, counter-clockwise, when the building is not the whole
    # rectangle (an L-shaped plan); empty for a rectangle.
    outline: list[Point] = []
    levels: list[Level]
    walls: list[Wall]
    openings: list[Opening]
    rooms: list[Room]
    slabs: list[Slab]
    brief_uri: str | None = None
    drawing_handles: dict[str, list[str]] = {}  # element id -> DXF entity handles in the plan drawing
    # Schema 0.2.0 (additive): rooms joined with no door, as room id pairs: shares of one open-plan space, and
    # a stair drawn only as UP / DN marks (the room with UP and the room with DN on the level above).
    open_links: list[tuple[str, str]] = []


# --- Checks (floor-plan phase B, OD-79) -------------------------------------------------------------


class RuleResult(BaseModel):
    """One rule applied to one plan element: a room, an opening, a level or the whole plan."""

    rule: str  # rule id in the pack, e.g. "min_area_m2.bedroom" or "access.reachable"
    element: str  # plan element id, or "plan"
    title: str  # the rule in plain words
    value: float | None = None
    limit: float | None = None
    unit: str | None = None
    passed: bool
    message: str
    sources: list[SourceLocator]  # the element's sources and the rule's row in the pack
    # From the pack's rule base (stage D5, OD-88), when it has one: why the rule exists, its category,
    # and the clause it follows (empty until a building code is chosen, OD-80).
    category: str | None = None
    why: str | None = None
    clause: str | None = None


class PlanChecks(BaseModel):
    """``plan_checks``: room and layout rules, and the plan's areas and quantities."""

    schema_version: str = SCHEMA_VERSION
    plan_uri: str
    pack: str
    rules_sha256: str
    illustrative: bool
    results: list[RuleResult]
    passed: int
    failed: int
    quantities: dict = {}


class SlabPanel(BaseModel):
    """One slab panel over one room, simply supported on the walls around it."""

    id: str
    slab: str  # slab id in the plan
    room: str  # the room below, whose walls carry the panel
    room_name: str
    level: int  # the level the slab carries (its floor, or the roof when level == number of levels)
    span_x_mm: float  # effective spans (clear span plus the support allowance)
    span_y_mm: float
    thickness_mm: float
    load_kN_m2: float  # characteristic load: self weight, finishes and imposed
    deflection_mm: float  # largest deflection under that load
    navier_mm: float  # thin-plate series solution for the same panel, as a cross-check
    limit_mm: float
    margin: float  # limit / deflection
    method: Literal["calculix", "navier"]
    elements: int | None = None
    sources: list[SourceLocator]


class SlabChecks(BaseModel):
    """``slab_checks``: deflection of every floor and roof slab panel against its limit."""

    schema_version: str = SCHEMA_VERSION
    plan_uri: str
    pack: str
    structure_sha256: str
    illustrative: bool
    material: dict
    panels: list[SlabPanel]
    skipped: list[str] = []  # rooms with no panel check, with the reason
    solver_version: str | None = None
