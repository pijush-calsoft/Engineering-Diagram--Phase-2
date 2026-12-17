"""``spatial_model`` (stage D8, OD-91): the floor plan in three dimensions, checked by Pascal Editor's code
and by ours, side by side.

Pascal Editor (https://github.com/pascalorg/editor, MIT) is vendored in ``pascal/``; its checks run on the
plan written as a Pascal scene: stair sizing, shape and headroom, the opening each stair cuts in the floor
above, its own self-check of the scene (``verify_scene``) and its walking graph. Ours run on the plan itself:
room volumes, rooms over rooms, and the walking routes of ``building_flows``. Where both measure the same
thing, ``agreements`` says whether they agree; a disagreement stops the run for review.

Schema 0.1.0. Heights in millimetres above the ground floor's slab top; plan points in millimetres, x east,
y north, as ``floor_plan``."""

from typing import Any, Literal

from pydantic import BaseModel

from edp_contracts.artifacts.floor_plan import Point
from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"


class Space(BaseModel):
    """A room as a volume: from its floor's top to the underside of the slab over it."""

    room: str
    name: str
    level: int
    floor_mm: float
    ceiling_mm: float | None = None  # None when nothing is over it
    clear_height_mm: float | None = None
    area_m2: float
    volume_m3: float | None = None


class Stack(BaseModel):
    """One room standing over another, and the plan area they share."""

    upper: str
    lower: str
    overlap_m2: float
    upper_wet: bool = False
    lower_wet: bool = False
    lower_habitable: bool = False


class Stair(BaseModel):
    """A stair room's stair as Pascal shapes and measures it."""

    room: str
    level: int
    to_level: int
    layout: Literal["straight", "l", "u"]
    turn: Literal["left", "right"] | None = None
    flights: list[int]  # risers per flight, bottom up
    riser_mm: float
    going_mm: float
    comfort_mm: float  # two risers and a going: the stride
    headroom_mm: float | None = None  # least clear height over the flight; None when nothing is over it
    diagnostics: list[str] = []  # Pascal's codes: going-target, comfort-target, headroom-target, riser-target
    opening: list[Point] | None = None  # the hole Pascal cuts in the floor above
    opening_m2: float = 0.0
    opening_outside_room_m2: float = 0.0  # of the opening, the area over a room that is not the stair's


class Walk(BaseModel):
    """Whether a room can be walked to from outside, by Pascal's walking graph and by our routes."""

    room: str
    pascal: bool | None = None  # None: Pascal did not run
    ours: bool | None = None  # None: no routes in the run


class Finding(BaseModel):
    """A problem in three dimensions, from Pascal's checks or ours, with the plan elements it is about."""

    source: Literal["pascal", "edp"]
    code: str
    message: str
    parts: list[str] = []
    severity: Literal["info", "review"] = "review"


class Agreement(BaseModel):
    """One quantity both Pascal and our code measure, and whether they agree."""

    id: str
    statement: str
    agree: bool | None  # None: one side did not run
    detail: str = ""
    checked: int = 0


class SpatialModel(BaseModel):
    schema_version: str = SCHEMA_VERSION
    plan_uri: str | None = None
    engine: str | None = None  # "pascal-core <version> @<commit>", or None when Pascal did not run
    spaces: list[Space] = []
    stacks: list[Stack] = []
    stairs: list[Stair] = []
    walks: list[Walk] = []
    findings: list[Finding] = []
    agreements: list[Agreement] = []
    scene: list[dict[str, Any]] = []  # the Pascal scene nodes, for the console's viewer and Pascal's editor
    sources: list[SourceLocator] = []
