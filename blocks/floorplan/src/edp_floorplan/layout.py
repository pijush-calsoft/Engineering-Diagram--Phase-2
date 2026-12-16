"""Lay out a ``PlanBrief`` as a ``FloorPlan`` (deterministic; no model call).

The layout is a rectangular footprint with outside walls, and either

- **one row** of rooms across the whole depth (``single_row_max_rooms`` rooms or fewer on every
  level), the rooms joined door to door, or
- **two rows** with a corridor between them along the width (west to east). Every room has a door
  onto the corridor; the entrance is at the corridor's west or east end, or in the outside wall of
  a living room for a south or north entrance.

The split between the rows is shared by every level, so corridor walls and the stair line up
storey to storey. Inside a row, rooms with a fixed width keep it and the others share what is left
in proportion to their target areas. Rooms needing light get a window sized by the pack's
window-to-floor ratio on their outside walls.

Coordinates: millimetres, x east, y north, origin at the footprint's south-west outside corner.
Room polygons are net (clear) outlines; walls are centrelines with a thickness.

Every size here comes from the brief or from ``domain_packs/residential/layout.json``, whose
values are illustrative (OD-80). A brief the layout cannot honour raises ``LayoutError`` with
reasons a person can act on; the design chat sends those reasons back to the model once.
"""

import math
from dataclasses import dataclass, field

from edp_contracts import Flag, SourceLocator
from edp_contracts.artifacts.floor_plan import (
    FloorPlan,
    Level,
    Opening,
    PlanBrief,
    Point,
    Room,
    RoomSpec,
    Slab,
    Wall,
)
from edp_floorplan.pack import LayoutPack

HALL_TYPES = {"hall"}
PUBLIC_TYPES = ("living", "hall", "kitchen", "dining")


class LayoutError(ValueError):
    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass
class _Slot:
    """A room placed in a row, before walls and openings are made."""

    spec: RoomSpec | None  # None for rooms the layout adds (stair, unassigned space)
    index: int | None  # position in brief.rooms
    name: str
    type: str
    target_m2: float | None
    fixed_w: float | None  # clear width, mm
    x0: float = 0.0  # clear extent
    x1: float = 0.0
    y0: float = 0.0
    y1: float = 0.0
    id: str = ""
    added: str | None = None  # why the layout added it


@dataclass
class _Level:
    index: int
    rows: list[list[_Slot]]  # one or two rows: [south, north] or [single]
    corridor: _Slot | None = None
    rooms: list[_Slot] = field(default_factory=list)


def _mm(m: float) -> float:
    return round(m * 1000.0, 1)


def layout(brief: PlanBrief, pack: LayoutPack, brief_source: SourceLocator) -> tuple[FloorPlan, list[Flag]]:
    """The plan for ``brief``, and flags for what the layout changed or could not do."""
    return _Layout(brief, pack, brief_source).run()


class _Layout:
    def __init__(self, brief: PlanBrief, pack: LayoutPack, brief_source: SourceLocator) -> None:
        self.b = brief
        self.p = pack
        self.src = brief_source
        self.flags: list[Flag] = []
        self.W = _mm(brief.footprint_width_m)
        self.D = _mm(brief.footprint_depth_m)
        self.te = pack["exterior_wall_thickness"]
        self.ti = pack["interior_wall_thickness"]
        self.H = pack["storey_height"]
        self.X0, self.X1 = self.te, self.W - self.te
        self.Y0, self.Y1 = self.te, self.D - self.te

    # --- sources --------------------------------------------------------------------------------

    def bsrc(self, handle: str) -> SourceLocator:
        return self.src.model_copy(update={"handle": handle})

    def psrc(self, *names: str) -> SourceLocator:
        return self.p.locator(*names)

    def flag(self, code: str, message: str, severity: str = "review", handle: str | None = None) -> None:
        target = self.bsrc(handle) if handle else None
        self.flags.append(Flag(code=code, message=message, severity=severity, target=target))  # type: ignore[arg-type]

    # --- main -----------------------------------------------------------------------------------

    def run(self) -> tuple[FloorPlan, list[Flag]]:
        b = self.b
        problems = []
        if self.X1 - self.X0 <= 0 or self.Y1 - self.Y0 <= 0:
            problems.append(
                f"the footprint {b.footprint_width_m:g} x {b.footprint_depth_m:g} m "
                "is smaller than its outside walls"
            )
        bad_levels = sorted({r.level for r in b.rooms if r.level >= b.levels})
        if bad_levels:
            problems.append(f"rooms are on level(s) {bad_levels} but the brief has {b.levels} level(s)")
        if problems:
            raise LayoutError(problems)

        levels = [self._slots_for_level(i) for i in range(b.levels)]
        double = any(len([s for r in lv.rows for s in r]) > self.p["single_row_max_rooms"] for lv in levels)
        if double:
            self._assign_rows(levels)
            ys, yn = self._split(levels)
            for lv in levels:
                self._place_double(lv, ys, yn)
        else:
            for lv in levels:
                self._place_single(lv)
        plan = self._build(levels, double)
        self._check_targets(levels)
        return plan, self.flags

    # --- rooms per level -----------------------------------------------------------------------

    def _stair_room_length(self) -> float:
        return self.p["stair_clear_length"]

    def _stair_room_depth(self) -> float:
        """Across the stair room: its flights side by side (a U-shaped stair has two, stage D8: Pascal
        Editor's stair preset, its flights turning on a half landing, sized in ``pascal/``)."""
        return self.p["stair_flights"] * self.p["stair_clear_width"]

    def _target(self, spec: RoomSpec) -> float:
        if spec.area_m2:
            return spec.area_m2
        if spec.width_m and spec.depth_m:
            return spec.width_m * spec.depth_m
        return self.p.default_area_m2.get(spec.type, self.p.default_area_m2.get("other", 8.0))

    def _slots_for_level(self, level: int) -> _Level:
        slots: list[_Slot] = []
        hall: _Slot | None = None
        for i, spec in enumerate(self.b.rooms):
            if spec.level != level:
                continue
            fixed = _mm(spec.width_m) if spec.width_m else None
            if spec.type == "stair":
                fixed = fixed or self._stair_room_length()
            slot = _Slot(spec, i, spec.name, spec.type, self._target(spec), fixed)
            if spec.type in HALL_TYPES and hall is None:
                hall = slot  # becomes the corridor when there is one
                continue
            slots.append(slot)
        if self.b.levels > 1 and not any(s.type == "stair" for s in slots):
            slots.insert(
                0,
                _Slot(
                    None,
                    None,
                    "Stair",
                    "stair",
                    None,
                    self._stair_room_length(),
                    added="a building with more than one level needs a stair on every level",
                ),
            )
            self.flag(
                "STAIR_ADDED",
                f"Level {level}: a stair was added because the building has {self.b.levels} levels",
                severity="info",
            )
        lv = _Level(level, [slots])
        lv.corridor = hall
        return lv

    def _assign_rows(self, levels: list[_Level]) -> None:
        """Split each level's rooms into a south row and a north row."""
        for lv in levels:
            rooms = lv.rows[0]
            south: list[_Slot] = []
            north: list[_Slot] = []
            free: list[_Slot] = []
            for s in rooms:
                side = s.spec.side if s.spec else ("north" if s.type == "stair" else "any")
                if s.type == "stair" and side in ("any", "east", "west"):
                    side = "north"
                (south if side == "south" else north if side == "north" else free).append(s)
            area = {"s": sum(self._area(s) for s in south), "n": sum(self._area(s) for s in north)}
            for s in sorted(free, key=lambda s: -self._area(s)):
                if area["s"] <= area["n"]:
                    south.append(s)
                    area["s"] += self._area(s)
                else:
                    north.append(s)
                    area["n"] += self._area(s)
            for row, other in ((south, north), (north, south)):
                if not row and len(other) > 1:
                    movable = [s for s in other if not (s.spec and s.spec.side in ("south", "north"))]
                    movable = [s for s in movable if s.type != "stair"]
                    if movable:
                        m = min(movable, key=self._area)
                        other.remove(m)
                        row.append(m)
            for row in (south, north):
                if not row:
                    row.append(
                        _Slot(
                            None, None, "Open space", "other", None, None, added="no room was asked for here"
                        )
                    )
                    self.flag(
                        "UNASSIGNED_SPACE",
                        f"Level {lv.index}: part of the floor has no room in the brief; "
                        "it is drawn as open space",
                    )
            lv.rows = [self._order(south), self._order(north)]

    def _area(self, s: _Slot) -> float:
        if s.target_m2:
            return s.target_m2
        if s.type == "stair":
            return self._stair_room_length() * self._stair_room_depth() / 1e6
        return self.p.default_area_m2.get(s.type, 8.0)

    @staticmethod
    def _order(row: list[_Slot]) -> list[_Slot]:
        def key(s: _Slot) -> int:
            side = s.spec.side if s.spec else "any"
            if s.type == "stair":
                return 0
            return {"west": 1, "east": 3}.get(side, 2)

        return sorted(row, key=key)  # stable: brief order within each group

    # --- double-loaded --------------------------------------------------------------------------

    def _split(self, levels: list[_Level]) -> tuple[float, float]:
        """Centrelines of the corridor's south and north walls, shared by every level."""
        c, ti = self.p["corridor_clear_width"], self.ti
        total = (self.Y1 - self.Y0) - c - 2 * ti  # clear depth left for the two rows
        a_s = sum(self._area(s) for lv in levels for s in lv.rows[0])
        a_n = sum(self._area(s) for lv in levels for s in lv.rows[1])
        fixed_s = [_mm(s.spec.depth_m) for lv in levels for s in lv.rows[0] if s.spec and s.spec.depth_m]
        fixed_n = [_mm(s.spec.depth_m) for lv in levels for s in lv.rows[1] if s.spec and s.spec.depth_m]
        stair_n = any(s.type == "stair" for lv in levels for s in lv.rows[1])
        stair_s = any(s.type == "stair" for lv in levels for s in lv.rows[0])
        if fixed_s:
            ds = max(fixed_s)
        elif fixed_n:
            ds = total - max(fixed_n)
        else:
            ds = total * a_s / (a_s + a_n) if a_s + a_n > 0 else total / 2
        dn = total - ds
        reasons = []
        minimum = self.p["min_row_clear_depth"]
        if stair_s:
            minimum_s = max(minimum, self._stair_room_depth())
        else:
            minimum_s = minimum
        minimum_n = max(minimum, self._stair_room_depth()) if stair_n else minimum
        if total < minimum_s + minimum_n:
            reasons.append(
                f"the footprint is {self.D / 1000:g} m deep; two rows of rooms and a corridor need at least "
                f"{(minimum_s + minimum_n + self.p['corridor_clear_width'] + 2 * (ti + self.te)) / 1000:g} m"
            )
        elif ds < minimum_s or dn < minimum_n:
            ds = min(max(ds, minimum_s), total - minimum_n)
            dn = total - ds
            self.flag(
                "ROW_DEPTH_ADJUSTED",
                f"Row depths set to {ds / 1000:.2f} m (south) and {dn / 1000:.2f} m (north) "
                "to keep rooms usable",
                severity="info",
            )
        if fixed_s and fixed_n and abs((total - max(fixed_s)) - max(fixed_n)) > 1:
            self.flag(
                "ROOM_SIZE_ADJUSTED",
                f"Both rows have a fixed depth; the north rooms are {dn / 1000:.2f} m deep, "
                f"not {max(fixed_n) / 1000:g} m, to fill the footprint",
            )
        if reasons:
            raise LayoutError(reasons)
        ys = self.Y0 + ds + ti / 2
        yn = ys + c + ti
        return ys, yn

    def _fill_row(self, row: list[_Slot], level: int, label: str) -> None:
        """Clear x extents along the row, west to east."""
        ti = self.ti
        length = (self.X1 - self.X0) - (len(row) - 1) * ti
        fixed = sum(s.fixed_w or 0 for s in row)
        flexible = [s for s in row if s.fixed_w is None]
        rest = length - fixed
        min_w = self.p["door_width"] + 2 * self.p["opening_end_clearance"]
        if rest < 0 or (flexible and rest < min_w * len(flexible)):
            need = fixed + min_w * len(flexible) + (len(row) - 1) * ti + 2 * self.te
            names = ", ".join(s.name for s in row)
            raise LayoutError(
                [
                    f"level {level} {label} row ({names}) needs at least {need / 1000:.1f} m of width, "
                    f"the footprint is {self.W / 1000:g} m wide"
                ]
            )
        # Share the rest in proportion to target area; a room that would fall below a door's width gets that
        # width, and the others share what is left (repeated until no room is below it).
        share: dict[int, float] = {}
        pool, open_ = rest, [i for i, s in enumerate(row) if s.fixed_w is None]
        while open_:
            weights = sum(self._area(row[i]) for i in open_)
            small = [i for i in open_ if pool * self._area(row[i]) / weights < min_w]
            if not small:
                for i in open_:
                    share[i] = pool * self._area(row[i]) / weights
                break
            for i in small:
                share[i] = min_w
                pool -= min_w
                open_.remove(i)
        widths = [s.fixed_w if s.fixed_w is not None else share[i] for i, s in enumerate(row)]
        if not flexible and rest > 1:
            widths[-1] += rest
            self.flag(
                "ROOM_SIZE_ADJUSTED",
                f"Level {level}: {row[-1].name} widened by {rest / 1000:.2f} m to fill the {label} row",
                handle=f"rooms[{row[-1].index}]" if row[-1].index is not None else None,
            )
        x = self.X0
        for s, w in zip(row, widths, strict=True):
            if s.type != "stair" and w < min_w:
                raise LayoutError([f"{s.name} would be {w / 1000:.2f} m wide, too narrow for its door"])
            s.x0, s.x1 = round(x, 1), round(x + w, 1)
            x += w + ti

    def _place_double(self, lv: _Level, ys: float, yn: float) -> None:
        ti = self.ti
        south, north = lv.rows
        self._fill_row(south, lv.index, "south")
        self._fill_row(north, lv.index, "north")
        for s in south:
            s.y0, s.y1 = self.Y0, round(ys - ti / 2, 1)
        for s in north:
            s.y0, s.y1 = round(yn + ti / 2, 1), self.Y1
        hall = lv.corridor or _Slot(
            None, None, "Hall", "hall", None, None, added="the corridor joining the rooms"
        )
        hall.x0, hall.x1, hall.y0, hall.y1 = self.X0, self.X1, round(ys + ti / 2, 1), round(yn - ti / 2, 1)
        lv.corridor = hall
        for s in north:
            if s.type == "stair" and s.y1 - s.y0 < self._stair_room_depth():
                raise LayoutError([f"the north rooms are too shallow for the stair on level {lv.index}"])

    # --- single row -----------------------------------------------------------------------------

    def _place_single(self, lv: _Level) -> None:
        row = lv.rows[0]
        if lv.corridor is not None:  # a hall in a small plan is an ordinary room
            row.insert(0, lv.corridor)
            lv.corridor = None
        if not row:
            row.append(
                _Slot(None, None, "Open space", "other", None, None, added="no room was asked for here")
            )
            self.flag(
                "UNASSIGNED_SPACE", f"Level {lv.index} has no rooms in the brief; it is drawn as open space"
            )
        lv.rows = [self._order(row)]
        self._fill_row(lv.rows[0], lv.index, "")
        for s in lv.rows[0]:
            s.y0, s.y1 = self.Y0, self.Y1

    # --- elements -------------------------------------------------------------------------------

    def _build(self, levels: list[_Level], double: bool) -> FloorPlan:
        b, p = self.b, self.p
        slab_t = p["slab_thickness"]
        wall_h = self.H - slab_t
        footprint: list[Point] = [(0.0, 0.0), (self.W, 0.0), (self.W, self.D), (0.0, self.D)]
        out_levels, walls, openings, rooms, slabs = [], [], [], [], []
        foot_src = self.bsrc("footprint")
        for lv in levels:
            z = lv.index * self.H
            out_levels.append(
                Level(
                    index=lv.index,
                    name="Ground floor" if lv.index == 0 else f"Level {lv.index}",
                    elevation=z,
                    height=self.H,
                    sources=[self.bsrc("levels"), self.psrc("storey_height")],
                )
            )
            slabs.append(
                Slab(
                    id=f"L{lv.index}.S",
                    level=lv.index,
                    polygon=footprint,
                    thickness=slab_t,
                    top=z,
                    sources=[foot_src, self.psrc("slab_thickness", "storey_height")],
                )
            )
            placed = [s for row in lv.rows for s in row] + ([lv.corridor] if lv.corridor else [])
            for n, s in enumerate(placed, start=1):
                s.id = f"L{lv.index}.R{n}"
                src = [self.bsrc(f"rooms[{s.index}]")] if s.index is not None else [foot_src]
                if s.type == "stair":
                    src.append(
                        self.psrc(
                            "stair_clear_width", "stair_clear_length", "stair_flights", "stair_landing_depth"
                        )
                    )
                if s is lv.corridor and s.spec is None:
                    src.append(self.psrc("corridor_clear_width"))
                rooms.append(
                    Room(
                        id=s.id,
                        level=lv.index,
                        name=s.name,
                        type=s.type,  # type: ignore[arg-type]
                        polygon=[(s.x0, s.y0), (s.x1, s.y0), (s.x1, s.y1), (s.x0, s.y1)],
                        area_m2=round((s.x1 - s.x0) * (s.y1 - s.y0) / 1e6, 2),
                        target_area_m2=s.target_m2 if s.spec else None,
                        sources=src,
                    )
                )
            lv.rooms = placed
            w, o = (self._elements_double if double else self._elements_single)(lv, z, wall_h)
            walls += w
            openings += o
        top = len(levels) * self.H
        slabs.append(
            Slab(
                id="ROOF",
                level=len(levels),
                polygon=footprint,
                thickness=slab_t,
                top=top,
                sources=[foot_src, self.psrc("slab_thickness", "storey_height")],
            )
        )
        openings = self._resolve_overlaps(walls, openings)
        if p["stair_opening"]:
            # The floor over a flight is cut away over the stair room, so the flight has headroom (stage D8,
            # OD-91); Pascal's stair check confirms the cut covers the opening the flight needs.
            stairs = [r for r in rooms if r.type == "stair"]
            for sl in slabs:
                if 0 < sl.level < len(levels):
                    sl.holes = [r.polygon for r in stairs if r.level == sl.level - 1]
                    if sl.holes:
                        sl.sources = [*sl.sources, self.psrc("stair_opening", "stair_clear_length")]
        return FloorPlan(
            name=b.name,
            footprint=(self.W, self.D),
            levels=out_levels,
            walls=walls,
            openings=openings,
            rooms=rooms,
            slabs=slabs,
        )

    def _wall(
        self,
        lv: _Level,
        n: list[int],
        start: Point,
        end: Point,
        exterior: bool,
        spaces: list[_Slot],
        wall_h: float,
    ) -> Wall:
        n[0] += 1
        t = self.te if exterior else self.ti
        name = "exterior_wall_thickness" if exterior else "interior_wall_thickness"
        return Wall(
            id=f"L{lv.index}.W{n[0]}",
            level=lv.index,
            start=(round(start[0], 1), round(start[1], 1)),
            end=(round(end[0], 1), round(end[1], 1)),
            thickness=t,
            height=wall_h,
            exterior=exterior,
            spaces=[s.id for s in spaces],
            sources=[self.bsrc("footprint"), self.psrc(name, "storey_height", "slab_thickness")],
        )

    def _opening(
        self,
        lv: _Level,
        n: list[int],
        wall: Wall,
        kind: str,
        centre: float,
        width: float,
        connects: list[_Slot],
        names: tuple[str, ...],
    ) -> Opening:
        n[0] += 1
        prefix = {"door": "D", "entrance": "E", "window": "G"}[kind]
        if kind == "window":
            height, sill = self.p["window_height"], self.p["window_sill"]
        else:
            height, sill = self.p["door_height"], 0.0
        horizontal = wall.start[1] == wall.end[1]
        offset = centre - (wall.start[0] if horizontal else wall.start[1])
        src = [self.bsrc(f"rooms[{s.index}]") for s in connects if s.index is not None] or [
            self.bsrc("footprint")
        ]
        return Opening(
            id=f"L{lv.index}.{prefix}{n[0]}",
            level=lv.index,
            wall=wall.id,
            kind=kind,  # type: ignore[arg-type]
            offset=round(offset, 1),
            width=round(width, 1),
            height=height,
            sill=sill,
            connects=[s.id for s in connects],
            sources=[*src, self.psrc(*names)],
        )

    def _windows(
        self,
        lv: _Level,
        n: list[int],
        room: _Slot,
        segments: list[tuple[Wall, float, float]],
    ) -> list[Opening]:
        """Windows on a room's outside wall segments: ``(wall, clear start, clear end)`` along the wall."""
        p = self.p
        end = p["opening_end_clearance"]
        out: list[Opening] = []
        if room.type in p.windowed_types:
            area = (room.x1 - room.x0) * (room.y1 - room.y0)
            # Whole millimetres, rounded up, so the window meets the ratio after rounding.
            need: float = math.ceil(p["window_to_floor_ratio"] * area / p["window_height"])
            names: tuple[str, ...] = (
                "window_to_floor_ratio",
                "window_height",
                "window_sill",
                "opening_end_clearance",
            )
        elif room.type in p.small_window_types:
            need = p["small_window_width"]
            names = ("small_window_width", "window_height", "window_sill", "opening_end_clearance")
        else:
            return out
        for wall, a, b in segments:
            if need <= 1:
                break
            room_for = (b - a) - 2 * end
            if room_for < 300:
                continue
            width = min(need, room_for)
            out.append(self._opening(lv, n, wall, "window", (a + b) / 2, width, [room], names))
            need -= width
        return out

    def _elements_double(self, lv: _Level, z: float, wall_h: float) -> tuple[list[Wall], list[Opening]]:
        te, ti = self.te, self.ti
        south, north = lv.rows
        hall = lv.corridor
        assert hall is not None
        nw, no = [0], [0]
        walls: list[Wall] = []
        ops: list[Opening] = []
        h = te / 2
        ext_west: list[tuple[Wall, float, float]] = []
        ext_east: list[tuple[Wall, float, float]] = []

        def bounds(row: list[_Slot], i: int) -> tuple[float, float]:
            lo = h if i == 0 else row[i].x0 - ti / 2
            hi = self.W - h if i == len(row) - 1 else row[i].x1 + ti / 2
            return lo, hi

        # Outside walls along the rows (south y = te/2, north y = D - te/2), one segment per room.
        for row, y in ((south, h), (north, self.D - h)):
            for i, s in enumerate(row):
                lo, hi = bounds(row, i)
                wall = self._wall(lv, nw, (lo, y), (hi, y), True, [s], wall_h)
                walls.append(wall)
                ops += self._windows(lv, no, s, [(wall, s.x0, s.x1)])
        # Outside end walls (west x = te/2, east x = W - te/2): south room, corridor, north room.
        ys_c = hall.y0 - ti / 2
        yn_c = hall.y1 + ti / 2
        for x, pick, store in ((h, 0, ext_west), (self.W - h, -1, ext_east)):
            for lo, hi, space in (
                (h, ys_c, south[pick]),
                (ys_c, yn_c, hall),
                (yn_c, self.D - h, north[pick]),
            ):
                wall = self._wall(lv, nw, (x, lo), (x, hi), True, [space], wall_h)
                walls.append(wall)
                store.append((wall, space.y0, space.y1))
        entrance_wall = None
        if self.b.entrance_side in ("west", "any"):
            entrance_wall = ext_west[1]
        elif self.b.entrance_side == "east":
            entrance_wall = ext_east[1]
        # Corridor walls, one segment per room, each with the room's door.
        for row, y in ((south, ys_c), (north, yn_c)):
            for i, s in enumerate(row):
                lo = self.X0 if i == 0 else s.x0 - ti / 2
                hi = self.X1 if i == len(row) - 1 else s.x1 + ti / 2
                wall = self._wall(lv, nw, (lo, y), (hi, y), False, [s, hall], wall_h)
                walls.append(wall)
                centre = (s.x0 + s.x1) / 2
                ops.append(
                    self._opening(
                        lv,
                        no,
                        wall,
                        "door",
                        centre,
                        self.p["door_width"],
                        [s, hall],
                        ("door_width", "door_height"),
                    )
                )
        # Partitions between rooms in a row.
        for row in (south, north):
            for left, right in zip(row, row[1:], strict=False):
                x = (left.x1 + right.x0) / 2
                walls.append(self._wall(lv, nw, (x, left.y0), (x, left.y1), False, [left, right], wall_h))
        # Windows on the end walls of corner rooms that still need light.
        for (wall, a, b), room in ((ext_west[0], south[0]), (ext_west[2], north[0])):
            if not any(o.connects == [room.id] and o.kind == "window" for o in ops):
                ops += self._windows(lv, no, room, [(wall, a, b)])
        for (wall, a, b), room in ((ext_east[0], south[-1]), (ext_east[2], north[-1])):
            if not any(o.connects == [room.id] and o.kind == "window" for o in ops):
                ops += self._windows(lv, no, room, [(wall, a, b)])
        if lv.index == 0:
            if entrance_wall is not None:
                wall, a, b = entrance_wall
                ops.append(
                    self._opening(
                        lv,
                        no,
                        wall,
                        "entrance",
                        (a + b) / 2,
                        self.p["entrance_door_width"],
                        [hall],
                        ("entrance_door_width", "door_height"),
                    )
                )
            else:
                ops += self._entrance_in_row(
                    lv, no, walls, south if self.b.entrance_side == "south" else north
                )
        return walls, ops

    def _entrance_in_row(
        self, lv: _Level, no: list[int], walls: list[Wall], row: list[_Slot]
    ) -> list[Opening]:
        """A south or north entrance: in the outside wall of the row's living room (or first public room)."""
        room = next((s for t in PUBLIC_TYPES for s in row if s.type == t), row[0])
        wall = next(w for w in walls if w.exterior and w.spaces == [room.id] and w.start[1] == w.end[1])
        width = self.p["entrance_door_width"]
        end = self.p["opening_end_clearance"]
        # Off to one side, so the window keeps the middle of the wall.
        centre = room.x0 + end + width / 2
        if room.type != "living" and room.type != "hall":
            self.flag(
                "ENTRANCE_INTO_ROOM",
                f"The {self.b.entrance_side} entrance opens into {room.name}; no hall is on that side",
                severity="info",
            )
        return [
            self._opening(
                lv,
                no,
                wall,
                "entrance",
                centre,
                width,
                [room],
                ("entrance_door_width", "door_height", "opening_end_clearance"),
            )
        ]

    def _elements_single(self, lv: _Level, z: float, wall_h: float) -> tuple[list[Wall], list[Opening]]:
        te = self.te
        row = lv.rows[0]
        nw, no = [0], [0]
        walls: list[Wall] = []
        ops: list[Opening] = []
        h = te / 2
        ti = self.ti
        sides: dict[str, list[tuple[Wall, float, float]]] = {}
        for i, s in enumerate(row):
            lo = h if i == 0 else s.x0 - ti / 2
            hi = self.W - h if i == len(row) - 1 else s.x1 + ti / 2
            south = self._wall(lv, nw, (lo, h), (hi, h), True, [s], wall_h)
            north = self._wall(lv, nw, (lo, self.D - h), (hi, self.D - h), True, [s], wall_h)
            walls += [south, north]
            segs = [(south, s.x0, s.x1), (north, s.x0, s.x1)]
            sides[s.id] = segs
            if i == 0:
                west = self._wall(lv, nw, (h, h), (h, self.D - h), True, [s], wall_h)
                walls.append(west)
                segs.append((west, s.y0, s.y1))
            if i == len(row) - 1:
                east = self._wall(lv, nw, (self.W - h, h), (self.W - h, self.D - h), True, [s], wall_h)
                walls.append(east)
                segs.append((east, s.y0, s.y1))
            ops += self._windows(lv, no, s, segs)
        for left, right in zip(row, row[1:], strict=False):
            x = (left.x1 + right.x0) / 2
            wall = self._wall(lv, nw, (x, left.y0), (x, left.y1), False, [left, right], wall_h)
            walls.append(wall)
            ops.append(
                self._opening(
                    lv,
                    no,
                    wall,
                    "door",
                    (left.y0 + left.y1) / 2,
                    self.p["door_width"],
                    [left, right],
                    ("door_width", "door_height"),
                )
            )
        if lv.index == 0:
            room = next((s for t in PUBLIC_TYPES for s in row if s.type == t), row[0])
            side = self.b.entrance_side
            segs = sides[room.id]
            pick = {"south": 0, "north": 1}.get(side)
            if side == "west" and room is row[0]:
                pick = 2
            if side == "east" and room is row[-1]:
                pick = len(segs) - 1
            if pick is None:
                pick = 0
                self.flag(
                    "ENTRANCE_SIDE_MOVED",
                    f"The entrance is on the south wall of {room.name}: that room has no {side} outside wall",
                    severity="info",
                )
            wall, a, b = segs[pick]
            width = self.p["entrance_door_width"]
            centre = a + self.p["opening_end_clearance"] + width / 2
            ops.append(
                self._opening(
                    lv,
                    no,
                    wall,
                    "entrance",
                    centre,
                    width,
                    [room],
                    ("entrance_door_width", "door_height", "opening_end_clearance"),
                )
            )
        return walls, ops

    def _resolve_overlaps(self, walls: list[Wall], openings: list[Opening]) -> list[Opening]:
        """Doors keep their place; a window that would run into a door on the same wall is narrowed to
        the free stretch beside it, or dropped (with a flag) when no stretch of 300 mm is left."""
        gap = self.p["opening_end_clearance"]
        kept: list[Opening] = []
        by_wall: dict[str, list[Opening]] = {}
        for o in openings:
            by_wall.setdefault(o.wall, []).append(o)
        for wall_id, ops in by_wall.items():
            doors = [o for o in ops if o.kind != "window"]
            kept += doors
            for w in (o for o in ops if o.kind == "window"):
                lo, hi = w.offset - w.width / 2, w.offset + w.width / 2
                for d in doors:
                    dlo, dhi = d.offset - d.width / 2 - gap, d.offset + d.width / 2 + gap
                    if hi <= dlo or lo >= dhi:
                        continue
                    # Keep the larger free stretch on either side of the door.
                    if dlo - lo >= hi - dhi:
                        hi = dlo
                    else:
                        lo = dhi
                if hi - lo < 300:
                    self.flag(
                        "WINDOW_DROPPED",
                        f"A window on wall {wall_id} was left out: a door takes the wall",
                        severity="info",
                    )
                    continue
                kept.append(
                    w.model_copy(update={"offset": round((lo + hi) / 2, 1), "width": round(hi - lo, 1)})
                )
        return sorted(kept, key=lambda o: (o.level, o.id))

    # --- checks the layout owes the person ------------------------------------------------------

    def _check_targets(self, levels: list[_Level]) -> None:
        tol = self.p["target_area_tolerance"]
        for lv in levels:
            for s in lv.rooms:
                if not s.spec or not s.target_m2:
                    continue
                got = (s.x1 - s.x0) * (s.y1 - s.y0) / 1e6
                if got < s.target_m2 * (1 - tol):
                    self.flag(
                        "TARGET_AREA_NOT_MET",
                        f"{s.name} is {got:.1f} m², below the {s.target_m2:g} m² asked for",
                        handle=f"rooms[{s.index}]",
                    )
