"""Lay out a ``PlanBrief`` as a ``FloorPlan`` (deterministic; no model call).

The layout is a footprint with outside walls (a rectangle, or a rectangle with one or two corners left out:
an L-shaped plan, stage D10), and either

- **one row** of rooms across the whole depth (``single_row_max_rooms`` rooms or fewer on every
  level), the rooms joined door to door, or
- **two rows** with a corridor between them along the width (west to east). Every room has a door
  onto the corridor; the entrance is at the corridor's west or east end, or in the outside wall of
  a living room for a south or north entrance.

The split between the rows is shared by every level, so corridor walls and the stair line up
storey to storey. Inside a row, rooms with a fixed width keep it and the others share what is left
in proportion to their target areas (by floor area where a cut corner makes the row shallower). Rooms needing
light get a window sized by the pack's window-to-floor ratio on their outside walls.

Stage D10 (OD-93) lifts three of the first limits. A corner may be left out: rooms there are shallower,
or L-shaped where the cut ends inside them, and the stair keeps to the row's other end. A room may be entered
through another (an en-suite through its bedroom): its door is in the wall between them, not on the corridor.
A door may stand near one end of its wall (the pack's ``door_at_end_types``, or ``door_at`` in the brief),
placed so that its clear zone (Pascal Editor's door keep-out, ``plangeom.door_keepout``) is clear of every
other door's on the level.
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
from edp_floorplan.plangeom import (
    DOOR_WALKWAY_DEPTH,
    Rect,
    aabbs_overlap,
    clear_dims,
    door_keepout,
    point_in_polygon,
    polygon_area,
    rect_less,
)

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
    host: str | None = None  # the room this one is entered through (stage D10)
    door_at: str = "any"
    poly: list[Point] | None = None  # clear outline when a cut corner makes it other than its rectangle

    def outline(self) -> list[Point]:
        if self.poly:
            return self.poly
        return [(self.x0, self.y0), (self.x1, self.y0), (self.x1, self.y1), (self.x0, self.y1)]

    def area(self) -> float:
        return polygon_area(self.outline())


@dataclass
class _Level:
    index: int
    rows: list[list[_Slot]]  # one or two rows: [south, north] or [single]
    corridor: _Slot | None = None
    rooms: list[_Slot] = field(default_factory=list)


def _mm(m: float) -> float:
    return round(m * 1000.0, 1)


def _same(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


def _pt(p: Point) -> Point:
    return (round(p[0], 1), round(p[1], 1))


def _clip(seg: tuple[Point, Point], r: Rect) -> tuple[Point, Point] | None:
    """The part of a west-east or south-north segment outside the region ``r`` (open on one side along each
    axis, as a corner region is); None when nothing is left."""
    (ax, ay), (bx, by) = seg
    if ay == by and r[1] < ay < r[3]:
        a, b, lo, hi = ax, bx, r[0], r[2]
    elif ax == bx and r[0] < ax < r[2]:
        a, b, lo, hi = ay, by, r[1], r[3]
    else:
        return seg
    if max(a, b) <= lo or min(a, b) >= hi:
        return seg
    if lo > -1e8:  # the region is everything past lo
        na, nb = min(a, lo), min(b, lo)
    else:
        na, nb = max(a, hi), max(b, hi)
    if abs(na - nb) < 1:
        return None
    return ((na, ay), (nb, by)) if ay == by else ((ax, na), (bx, nb))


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
        # Corners left out (stage D10): each as (corner, the part left out, the clear space it takes from the
        # rooms: the part left out and the outside walls along it).
        self.cuts: list[tuple[str, Rect, Rect]] = []
        for c in brief.footprint_cuts:
            cw, cd = _mm(c.width_m), _mm(c.depth_m)
            east, north = c.corner.endswith("east"), c.corner.startswith("north")
            x0, x1 = (self.W - cw, self.W) if east else (0.0, cw)
            y0, y1 = (self.D - cd, self.D) if north else (0.0, cd)
            clear = (
                x0 - self.te if east else 0.0,
                y0 - self.te if north else 0.0,
                self.W if east else x1 + self.te,
                self.D if north else y1 + self.te,
            )
            self.cuts.append((c.corner, (x0, y0, x1, y1), clear))
        self.outline: list[Point] = rect_less((0.0, 0.0, self.W, self.D), [c[1] for c in self.cuts])
        self.entrance_x = self.W if brief.entrance_side == "east" else 0.0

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
        problems += self._cut_problems() + self._through_problems()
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
        self._shape(levels)
        plan = self._build(levels, double)
        self._check_targets(levels)
        return plan, self.flags

    # --- corners left out and rooms entered through rooms (stage D10) ---------------------------------

    def _cut_problems(self) -> list[str]:
        out = []
        corners = [c[0] for c in self.cuts]
        for corner in sorted({c for c in corners if corners.count(c) > 1}):
            out.append(f"the {corner} corner is left out twice")
        min_w = self.p["door_width"] + 2 * self.p["opening_end_clearance"]
        for side in ("north", "south", "east", "west"):
            on = [c for c in self.cuts if side in c[0]]
            if side in ("north", "south"):
                left = self.W - sum(c[1][2] - c[1][0] for c in on)
                if on and left < 2 * self.te + min_w:
                    out.append(
                        f"the corners left out along the {side} side leave {left / 1000:g} m of it; "
                        f"at least {(2 * self.te + min_w) / 1000:g} m must stay"
                    )
            else:
                left = self.D - sum(c[1][3] - c[1][1] for c in on)
                need = 2 * self.te + self.p["min_row_clear_depth"]
                if on and left < need:
                    out.append(
                        f"the corners left out along the {side} side leave {left / 1000:g} m of it; "
                        f"at least {need / 1000:g} m must stay"
                    )
        for corner, part, _ in self.cuts:
            if part[2] - part[0] >= self.W or part[3] - part[1] >= self.D:
                out.append(f"the {corner} corner left out is as large as the footprint")
        return out

    def _through_problems(self) -> list[str]:
        out = []
        by_name = {(r.level, r.name.strip().lower()): r for r in self.b.rooms}
        for r in self.b.rooms:
            if not r.through:
                continue
            host = by_name.get((r.level, r.through.strip().lower()))
            if host is None:
                out.append(f"{r.name} is to be entered through {r.through}, which is not on level {r.level}")
            elif host is r:
                out.append(f"{r.name} cannot be entered through itself")
            elif host.through:
                out.append(
                    f"{r.name} is to be entered through {host.name}, which is itself entered through a room"
                )
            elif host.type == "stair" or r.type in ("stair", "hall"):
                out.append(
                    f"{r.name} cannot be entered through {host.name}: "
                    "a stair or hall is entered from the corridor"
                )
        return out

    def _cuts_on(self, label: str) -> list[tuple[str, Rect, Rect]]:
        """The corners left out that touch a row: the north row (or a single row) for north corners, and so
        on."""
        if label in ("north", "south"):
            return [c for c in self.cuts if c[0].startswith(label)]
        return list(self.cuts)

    def _shape(self, levels: list[_Level]) -> None:
        """Every room's clear outline, less the corners left out; a stair or corridor keeps its rectangle."""
        clears = [c[2] for c in self.cuts]
        if not clears:
            return
        for lv in levels:
            for s in [x for row in lv.rows for x in row] + ([lv.corridor] if lv.corridor else []):
                hit = [c for c in clears if c[0] < s.x1 and c[2] > s.x0 and c[1] < s.y1 and c[3] > s.y0]
                if not hit:
                    continue
                poly = rect_less((s.x0, s.y0, s.x1, s.y1), hit)
                if len(poly) < 4 or polygon_area(poly) < 1.0:
                    raise LayoutError([f"the corner left out takes all of {s.name} on level {lv.index}"])
                if s.type == "stair" or s is lv.corridor:
                    raise LayoutError(
                        [
                            f"the corner left out takes part of the {s.name.lower()} on level {lv.index}; "
                            "leave out a smaller corner or another one"
                        ]
                    )
                s.poly = poly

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
            if spec.through and spec.through.strip().lower() not in {
                r.name.strip().lower() for r in self.b.rooms if r.type in HALL_TYPES
            }:
                slot.host = spec.through.strip()
            slot.door_at = spec.door_at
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
            through = [s for s in rooms if s.host]
            rooms = [s for s in rooms if not s.host]
            for s in rooms:
                side = s.spec.side if s.spec else ("north" if s.type == "stair" else "any")
                if s.type == "stair" and side in ("any", "east", "west"):
                    side = "north"
                (south if side == "south" else north if side == "north" else free).append(s)

            def unit(
                s: _Slot, through: list[_Slot] = through
            ) -> float:  # a room and those entered through it
                return self._area(s) + sum(self._area(t) for t in through if _same(t.host or "", s.name))

            # A corner left out takes floor from its row: counted as if a room had it, so the rows stay even.
            lost = self._lost()
            area = {"s": lost[0] + sum(unit(s) for s in south), "n": lost[1] + sum(unit(s) for s in north)}
            for s in sorted(free, key=lambda s: -unit(s)):
                if area["s"] <= area["n"]:
                    south.append(s)
                    area["s"] += unit(s)
                else:
                    north.append(s)
                    area["n"] += unit(s)
            for row, other in ((south, north), (north, south)):
                if not row and len(other) > 1:
                    movable = [s for s in other if not (s.spec and s.spec.side in ("south", "north"))]
                    movable = [s for s in movable if s.type != "stair"]
                    if movable:
                        m = min(movable, key=self._area)
                        other.remove(m)
                        row.append(m)
            for t in through:
                row = south if any(_same(t.host or "", s.name) for s in south) else north
                side = t.spec.side if t.spec else "any"
                if side in ("south", "north") and (row is south) != (side == "south"):
                    self.flag(
                        "THROUGH_ROOM_SIDE",
                        f"{t.name} is on the {'south' if row is south else 'north'} side, beside {t.host}, "
                        f"not on the {side} side",
                        handle=f"rooms[{t.index}]",
                    )
                row.append(t)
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
            lv.rows = [self._order(south, "south"), self._order(north, "north")]

    def _area(self, s: _Slot) -> float:
        if s.target_m2:
            return s.target_m2
        if s.type == "stair":
            return self._stair_room_length() * self._stair_room_depth() / 1e6
        return self.p.default_area_m2.get(s.type, 8.0)

    def _order(self, row: list[_Slot], label: str) -> list[_Slot]:
        """West to east: the stair first (last when the row's west corner is left out), rooms asked for on the
        west or east, and each room entered through another just east of it."""
        cuts = self._cuts_on(label)
        stair_east = any("west" in c[0] for c in cuts) and not any("east" in c[0] for c in cuts)

        def key(s: _Slot) -> int:
            side = s.spec.side if s.spec else "any"
            if s.type == "stair":
                return 4 if stair_east else 0
            return {"west": 1, "east": 3}.get(side, 2)

        out = sorted((s for s in row if not s.host), key=key)  # stable: brief order within each group
        for t in (s for s in row if s.host):
            at = next((i for i, s in enumerate(out) if _same(t.host or "", s.name)), None)
            out.insert(len(out) if at is None else at + 1, t)
        return out

    # --- double-loaded --------------------------------------------------------------------------

    def _lost(self) -> tuple[float, float]:
        """The floor (m2) the corners left out take from the south row and from the north row of a level."""
        return (
            sum((c[2] - c[0]) * (c[3] - c[1]) / 1e6 for k, _, c in self.cuts if k.startswith("south")),
            sum((c[2] - c[0]) * (c[3] - c[1]) / 1e6 for k, _, c in self.cuts if k.startswith("north")),
        )

    def _split(self, levels: list[_Level]) -> tuple[float, float]:
        """Centrelines of the corridor's south and north walls, shared by every level."""
        c, ti = self.p["corridor_clear_width"], self.ti
        total = (self.Y1 - self.Y0) - c - 2 * ti  # clear depth left for the two rows
        lost_s, lost_n = self._lost()
        a_s = sum(self._area(s) for lv in levels for s in lv.rows[0]) + lost_s * len(levels)
        a_n = sum(self._area(s) for lv in levels for s in lv.rows[1]) + lost_n * len(levels)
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
        else:
            # A row a corner is left out of must be deep enough beside the corner for the rooms there: the
            # corridor moves away from the corner as far as the other row allows.
            for corner, part, clear in self.cuts:
                north = corner.startswith("north")
                into = (self.Y1 - clear[1]) if north else (clear[3] - self.Y0)  # depth the corner takes
                room = total - (minimum_s if north else minimum_n)  # the deepest the row can be
                if into + minimum > room:
                    most = (part[3] - part[1]) - (into + minimum - room)
                    reasons.append(
                        f"the {corner} corner left out is {(part[3] - part[1]) / 1000:g} m deep; at most "
                        f"{max(most, 0) / 1000:.2f} m leaves the {'north' if north else 'south'} rooms there "
                        f"{minimum / 1000:g} m deep"
                    )
                elif north:
                    minimum_n = max(minimum_n, into + minimum)
                else:
                    minimum_s = max(minimum_s, into + minimum)
        if reasons:
            raise LayoutError(reasons)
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
        ys = self.Y0 + ds + ti / 2
        yn = ys + c + ti
        return ys, yn

    def _fill_row(self, row: list[_Slot], level: int, label: str, band: tuple[float, float]) -> None:
        """Clear x extents along the row, west to east."""
        cuts = [c[2] for c in self.cuts if c[2][1] < band[1] and c[2][3] > band[0]]
        if cuts:
            self._fill_row_cut(row, level, label, band, cuts)
            return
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

    def _depth_at(self, x: float, band: tuple[float, float], cuts: list[Rect]) -> float:
        """The row's clear depth at ``x``: less what a corner left out takes."""
        d = band[1] - band[0]
        for c in cuts:
            if c[0] < x < c[2]:
                d -= max(0.0, min(band[1], c[3]) - max(band[0], c[1]))
        return d

    def _x_for_area(self, x: float, area: float, band: tuple[float, float], cuts: list[Rect]) -> float:
        """Where, going east from ``x``, the row's floor reaches ``area`` (mm²)."""
        stops = sorted({v for c in cuts for v in (c[0], c[2]) if v > x})
        for q in [*stops, math.inf]:
            d = self._depth_at(x + 0.5 if q == math.inf else (x + q) / 2, band, cuts)
            if d > 0 and area <= (q - x) * d:
                return x + area / d
            if d > 0:
                area -= (q - x) * d
            x = q
        return x

    def _fill_row_cut(
        self, row: list[_Slot], level: int, label: str, band: tuple[float, float], cuts: list[Rect]
    ) -> None:
        """A row a corner left out makes shallower at one end: the rooms share its floor area, not its length,
        in proportion to their targets (rooms with a fixed width keep it). A partition that would leave a room
        an arm narrower than the pack's least arm (``min_arm_width``) beside a cut corner is put on the
        corner's face, or an arm's width from it, whichever keeps the rooms nearest their targets and wide
        enough for their size; the rooms either side then share again what is left to them. Each room (with
        those entered through it) that may go anywhere in the row is tried at the corner's end, and the order
        that keeps the rooms nearest their targets is kept."""
        best: tuple[float, list[_Slot], list[tuple[float, float]]] | None = None
        for order in self._cut_orders(row, cuts):
            spans = self._cut_spans(order, band, cuts)
            if spans is not None:
                score = self._misfit(order, spans, band, cuts)
                if best is None or score < best[0] - 1e-9:
                    best = (score, order, spans)
        if best is None:
            names = ", ".join(s.name for s in row)
            raise LayoutError(
                [f"level {level} {label} row ({names}) does not fit the {self.W / 1000:g} m wide footprint"]
            )
        row[:] = best[1]
        for s, (a, b) in zip(row, best[2], strict=True):
            s.x0, s.x1 = round(a, 1), round(b, 1)

    def _cut_orders(self, row: list[_Slot], cuts: list[Rect]) -> list[list[_Slot]]:
        """The row as ordered, and with each group that may go anywhere (a room and those entered through
        it) moved to the end of the row a corner is left out of."""
        groups: list[list[_Slot]] = []
        for s in row:
            if s.host and groups and any(_same(s.host, g.name) for g in groups[-1]):
                groups[-1].append(s)
            else:
                groups.append([s])

        def free(g: list[_Slot]) -> bool:
            s = g[0]
            return (
                s.type != "stair" and s.fixed_w is None and not (s.spec and s.spec.side in ("west", "east"))
            )

        orders = [list(row)]
        for west in sorted({c[0] <= self.X0 + 1 for c in cuts}, reverse=True):
            idx = [i for i, g in enumerate(groups) if free(g)]
            if not idx:
                continue
            for i in idx:
                if i == (min(idx) if west else max(idx)):
                    continue  # already at that end
                rest = [g for j, g in enumerate(groups) if j != i]
                # The end slot among the free groups: before the first (west) or after the last (east).
                at = min(idx) if west else max(idx)
                at = at if west else at - (1 if i < at else 0)
                new = (
                    rest[:at] + [groups[i]] + rest[at:]
                    if west
                    else rest[: at + 1] + [groups[i]] + rest[at + 1 :]
                )
                flat = [s for g in new for s in g]
                if flat not in orders:
                    orders.append(flat)
        return orders

    def _cut_spans(
        self, row: list[_Slot], band: tuple[float, float], cuts: list[Rect]
    ) -> list[tuple[float, float]] | None:
        """The rooms' spans in this order, partitions near a cut corner's face moved as ``_fill_row_cut``
        says. None when they do not fit."""
        arm = self.p["min_arm_width"] if "min_arm_width" in self.p.settings else self.p["min_row_clear_depth"]
        n = len(row)
        fixed: dict[int, float] = {}  # partition i (between rooms i and i + 1): where room i ends
        spans = self._share(row, band, cuts, fixed)
        if spans is None:
            return None
        faces = sorted({f for c in cuts for f in (c[0], c[2]) if self.X0 < f < self.X1})
        for i in range(n - 1):
            if row[i].fixed_w is not None or row[i + 1].fixed_w is not None:
                continue
            edge = spans[i][1]
            near = [f for f in faces if 0 < abs(edge - f) < arm]
            if not near:
                continue
            f = min(near, key=lambda v: abs(edge - v))
            options = [f, f - arm if edge < f else f + arm]
            best: tuple[float, list[tuple[float, float]], float] | None = None
            for x in options:
                got = self._share(row, band, cuts, fixed | {i: x})
                if got is not None:
                    score = self._misfit(row, got, band, cuts)
                    if best is None or score < best[0]:
                        best = (score, got, x)
            if best is not None and best[0] < self._misfit(row, spans, band, cuts):
                spans, fixed[i] = best[1], best[2]
        return spans

    def _share(
        self, row: list[_Slot], band: tuple[float, float], cuts: list[Rect], fixed: dict[int, float]
    ) -> list[tuple[float, float]] | None:
        """The rooms' spans when each run of rooms between fixed partitions shares its floor by area (a room
        too narrow for a door is given the least width for one; the room at the corridor's end where the
        entrance is, the least width for a door clear of the entrance's swing). None when they do not fit."""
        ti = self.ti
        n = len(row)
        door = self.p["door_width"] + 2 * self.p["opening_end_clearance"]
        least = [door] * n
        if self.b.entrance_side in ("west", "any", "east"):
            at = n - 1 if self.b.entrance_side == "east" else 0
            if row[at].type != "stair":
                least[at] = self._entrance_end_width()
        cuts_at = sorted(fixed)
        starts = [0] + [i + 1 for i in cuts_at]
        ends = [i for i in cuts_at] + [n - 1]
        x_from = [self.X0] + [fixed[i] + ti for i in cuts_at]
        x_to = [fixed[i] for i in cuts_at] + [self.X1]
        out: list[tuple[float, float]] = []
        for i0, i1, xa, xb in zip(starts, ends, x_from, x_to, strict=True):
            run = row[i0 : i1 + 1]
            narrow: set[int] = set()

            def place(
                k: float, run: list[_Slot] = run, xa: float = xa, narrow: set[int] = narrow, i0: int = i0
            ) -> list:
                got, x = [], xa
                for j, s in enumerate(run):
                    if s.fixed_w is not None or j in narrow:
                        end = x + (s.fixed_w if s.fixed_w is not None else least[i0 + j])
                    else:
                        end = self._x_for_area(x, k * self._area(s) * 1e6, band, cuts)
                    got.append((x, end))
                    x = end + ti
                return got

            while True:
                if place(0.0)[-1][1] > xb + 0.5:
                    return None
                lo, hi = 0.0, 4.0 * (self.X1 - self.X0) * (band[1] - band[0]) / 1e6
                for _ in range(80):
                    mid = (lo + hi) / 2
                    if place(mid)[-1][1] > xb:
                        hi = mid
                    else:
                        lo = mid
                spans = place(lo)
                small = {
                    j
                    for j, (a, b) in enumerate(spans)
                    if run[j].fixed_w is None
                    and j not in narrow
                    and b - a < least[i0 + j] - 0.5
                    and run[j].type != "stair"
                }
                if not small:
                    break
                narrow |= small
            spans[-1] = (spans[-1][0], xb)
            out += spans
        return out

    def _entrance_end_width(self) -> float:
        """The least width of a room at the corridor's end where the entrance is: the entrance swings its own
        width into the corridor, and a door beside it opens a walkway's width past that."""
        return (
            self.p["entrance_door_width"]
            + DOOR_WALKWAY_DEPTH
            + self.p["door_width"]
            + self.p["opening_end_clearance"]
        )

    def _misfit(
        self, row: list[_Slot], spans: list[tuple[float, float]], band: tuple[float, float], cuts: list[Rect]
    ) -> float:
        """How far the rooms are from their targets (the sum of their squared relative misses), with a room
        narrower than its size wants (two-thirds of the side of a square of its target area, at most the
        pack's least arm) counted as missing by a whole target, and so is a room at the corridor's end where
        the entrance is too narrow for its door to keep clear of the entrance's swing."""
        arm = self.p["min_arm_width"] if "min_arm_width" in self.p.settings else self.p["min_row_clear_depth"]
        total = 0.0
        # The entrance in the corridor's end wall swings its own width into the corridor: a door beside it
        # opens past that, a walkway's width on.
        if self.b.entrance_side in ("west", "any", "east"):
            end = self.X0 if self.b.entrance_side != "east" else self.X1
            clear = self._entrance_end_width()
            for s, (a, b) in zip(row, spans, strict=True):
                if (
                    s.type != "stair"
                    and s.fixed_w is None
                    and (a, b)[end != self.X0] == end
                    and b - a < clear
                ):
                    total += 1.0
        for s, (a, b) in zip(row, spans, strict=True):
            if s.fixed_w is not None or s.type == "stair":
                continue
            poly = rect_less((a, band[0], b, band[1]), cuts)
            if not poly:
                return math.inf
            want = self._area(s) * 1e6
            total += ((polygon_area(poly) - want) / want) ** 2
            if clear_dims(poly)[0] < min(arm, 0.67 * math.sqrt(want)) - 1:
                total += 1.0
        return total

    def _place_double(self, lv: _Level, ys: float, yn: float) -> None:
        ti = self.ti
        south, north = lv.rows
        self._fill_row(south, lv.index, "south", (self.Y0, round(ys - ti / 2, 1)))
        self._fill_row(north, lv.index, "north", (round(yn + ti / 2, 1), self.Y1))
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
        lv.rows = [self._order(row, "")]
        for corner, part, clear in self.cuts:
            left = (clear[1] - self.Y0) if corner.startswith("north") else (self.Y1 - clear[3])
            if left < self.p["min_row_clear_depth"]:
                raise LayoutError(
                    [
                        f"the {corner} corner left out is {(part[3] - part[1]) / 1000:g} m deep; "
                        f"the rooms there would be {max(left, 0) / 1000:.2f} m deep, "
                        f"less than {self.p['min_row_clear_depth'] / 1000:g} m"
                    ]
                )
        self._fill_row(lv.rows[0], lv.index, "", (self.Y0, self.Y1))
        for s in lv.rows[0]:
            s.y0, s.y1 = self.Y0, self.Y1

    # --- elements -------------------------------------------------------------------------------

    def _build(self, levels: list[_Level], double: bool) -> FloorPlan:
        b, p = self.b, self.p
        slab_t = p["slab_thickness"]
        wall_h = self.H - slab_t
        footprint: list[Point] = list(self.outline)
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
                        polygon=s.outline(),
                        area_m2=round(s.area() / 1e6, 2),
                        target_area_m2=s.target_m2 if s.spec else None,
                        sources=src,
                    )
                )
            lv.rooms = placed
            w, o = (self._elements_double if double else self._elements_single)(lv, z, wall_h)
            w, o = self._apply_cuts(lv, w, o, wall_h)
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
            outline=footprint if self.cuts else [],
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
            area = room.area()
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
        # Doors between a room and the room entered through it are placed first, then each corridor door, each
        # where its clear zone keeps clear of the others' (and of the entrance's).
        zones: list[Rect] = []
        if lv.index == 0 and entrance_wall is not None:
            ew, ea, eb = entrance_wall
            zones.append(self._zone(ew, (ea + eb) / 2, self.p["entrance_door_width"], hall))
        between: dict[tuple[str, str], float] = {}
        for row in (south, north):
            for left, right in zip(row, row[1:], strict=False):
                pair = self._through_pair(left, right)
                if pair is None:
                    continue
                x = (left.x1 + right.x0) / 2
                probe = self._probe((x, left.y0), (x, left.y1))
                near = left.y1 if row is south else left.y0  # the corridor's end of the wall
                spots = self._spots(left.y0, left.y1, near, "end")
                between[(left.name, right.name)] = self._spot(probe, spots, pair[0], zones, pair)
        for row, y in ((south, ys_c), (north, yn_c)):
            for i, s in enumerate(row):
                lo = self.X0 if i == 0 else s.x0 - ti / 2
                hi = self.X1 if i == len(row) - 1 else s.x1 + ti / 2
                wall = self._wall(lv, nw, (lo, y), (hi, y), False, [s, hall], wall_h)
                walls.append(wall)
                if s.host:
                    continue  # entered through the room beside it, not from the corridor
                near = s.x0 if abs(s.x0 - self.entrance_x) <= abs(s.x1 - self.entrance_x) else s.x1
                spots = self._spots(s.x0, s.x1, near, self._door_at(s))
                centre = self._spot(wall, spots, s, zones, (s, hall))
                ops.append(
                    self._opening(
                        lv,
                        no,
                        wall,
                        "door",
                        centre,
                        self.p["door_width"],
                        [s, hall],
                        ("door_width", "door_height", "opening_end_clearance")
                        if centre != (s.x0 + s.x1) / 2
                        else ("door_width", "door_height"),
                    )
                )
        # Partitions between rooms in a row, with the door to a room entered through its neighbour.
        for row in (south, north):
            for left, right in zip(row, row[1:], strict=False):
                x = (left.x1 + right.x0) / 2
                wall = self._wall(lv, nw, (x, left.y0), (x, left.y1), False, [left, right], wall_h)
                walls.append(wall)
                pair = self._through_pair(left, right)
                if pair is not None:
                    ops.append(
                        self._opening(
                            lv,
                            no,
                            wall,
                            "door",
                            between[(left.name, right.name)],
                            self.p["door_width"],
                            list(pair),
                            ("door_width", "door_height", "opening_end_clearance"),
                        )
                    )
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

    # --- doors placed by their clear zones (stage D10) ------------------------------------------------

    def _probe(self, start: Point, end: Point) -> Wall:
        """A wall not yet numbered, to place a door on."""
        return Wall(
            id="?", level=0, start=start, end=end, thickness=self.ti, height=0.0, exterior=False, sources=[]
        )

    def _door_at(self, s: _Slot) -> str:
        if s.door_at != "any":
            return s.door_at
        return "end" if s.type in self.p.door_at_end_types else "middle"

    def _spots(self, a: float, b: float, near: float, at: str) -> list[float]:
        """Where along a room's stretch of wall (``a`` to ``b``) its door may stand, best first: near the end
        ``near``, at the far end, in the middle (or the middle first)."""
        w, e = self.p["door_width"], self.p["opening_end_clearance"]
        mid = (a + b) / 2
        lo, hi = a + e + w / 2, b - e - w / 2
        if hi - lo < 1:
            return [mid]
        n, f = (lo, hi) if abs(near - a) <= abs(near - b) else (hi, lo)
        return [n, f, mid] if at == "end" else [mid, n, f]

    def _zone(self, wall: Wall, centre: float, width: float, room: _Slot) -> Rect:
        """The door's clear zone (Pascal's keep-out): the leaf's sweep on the side of the room it opens into,
        a walkway on the other."""
        horizontal = wall.start[1] == wall.end[1]
        local = centre - (wall.start[0] if horizontal else wall.start[1])
        k = door_keepout("", wall.id, wall.start, wall.end, local, width, "", clear_depth=width)
        assert k is not None
        reach = wall.thickness / 2 + 50
        probe = (k.centre[0] + k.normal[0] * reach, k.centre[1] + k.normal[1] * reach)
        swing = "inward" if point_in_polygon(probe, room.outline(), False) else "outward"
        k = door_keepout("", wall.id, wall.start, wall.end, local, width, swing, clear_depth=width)
        assert k is not None
        return k.box

    def _spot(self, wall: Wall, spots: list[float], served: _Slot, zones: list[Rect], pair: tuple) -> float:
        """The first place whose clear zone keeps clear of the doors placed so far on the level."""
        width = self.p["door_width"]
        for c in spots:
            z = self._zone(wall, c, width, served)
            if not any(aabbs_overlap(z, o) for o in zones):
                zones.append(z)
                return c
        zones.append(self._zone(wall, spots[0], width, served))
        self.flag(
            "DOOR_ZONES_OVERLAP",
            f"The door between {pair[0].name} and {pair[1].name}: no place on its wall keeps its swing clear "
            "of another door's",
        )
        return spots[0]

    @staticmethod
    def _through_pair(a: _Slot, b: _Slot) -> tuple[_Slot, _Slot] | None:
        """(The room entered through the other, the other) when one neighbour is entered through the other."""
        if a.host and _same(a.host, b.name):
            return a, b
        if b.host and _same(b.host, a.name):
            return b, a
        return None

    # --- corners left out (stage D10) -------------------------------------------------------------------

    def _region(self, corner: str, part: Rect, inner: bool) -> Rect:
        """Where no wall may run once the corner is left out: past the new outside walls' centrelines (outside
        walls), or past their faces (inner walls)."""
        h, big = self.te / 2, 1e9
        east, north = corner.endswith("east"), corner.startswith("north")
        xw = part[0] - h if east else part[2] + h
        yw = part[1] - h if north else part[3] + h
        if inner:
            xw, yw = xw - h if east else xw + h, yw - h if north else yw + h
        return (xw if east else -big, yw if north else -big, big if east else xw, big if north else yw)

    def _cut_walls(self, lv: _Level, n: list[int], corner: str, part: Rect, wall_h: float) -> list[Wall]:
        """The outside walls along a corner left out, one piece per room behind them."""
        h = self.te / 2
        east, north = corner.endswith("east"), corner.startswith("north")
        xw = part[0] - h if east else part[2] + h
        yw = part[1] - h if north else part[3] + h
        far_y = self.D - h if north else h
        far_x = self.W - h if east else h
        out = []
        for along_y, at, face, lo, hi in (
            (True, xw, xw - h if east else xw + h, min(yw, far_y), max(yw, far_y)),
            (False, yw, yw - h if north else yw + h, min(xw, far_x), max(xw, far_x)),
        ):
            spans: list[tuple[float, float, _Slot]] = []
            for s in lv.rooms:
                poly = s.outline()
                for a, b in zip(poly, poly[1:] + poly[:1], strict=True):
                    k = 0 if along_y else 1
                    if abs(a[k] - face) < 0.5 and abs(b[k] - face) < 0.5:
                        u, v = sorted((a[1 - k], b[1 - k]))
                        if v > lo and u < hi:
                            spans.append((u, v, s))
            spans.sort(key=lambda t: t[0])
            for i, (u, v, s) in enumerate(spans):
                start = lo if i == 0 else (spans[i - 1][1] + u) / 2
                end = hi if i == len(spans) - 1 else (v + spans[i + 1][0]) / 2
                pts = ((at, start), (at, end)) if along_y else ((start, at), (end, at))
                out.append(self._wall(lv, n, pts[0], pts[1], True, [s], wall_h))
        return out

    @staticmethod
    def _extent(s: _Slot, w: Wall) -> tuple[float, float]:
        """How far along wall ``w`` room ``s`` runs (its clear outline's edges on the wall's faces)."""
        horizontal = w.start[1] == w.end[1]
        k = 1 if horizontal else 0
        c = w.start[k]
        lo, hi = sorted((w.start[1 - k], w.end[1 - k]))
        poly = s.outline()
        found: list[float] = []
        for a, b in zip(poly, poly[1:] + poly[:1], strict=True):
            if abs(a[k] - b[k]) < 0.5 and abs(abs(a[k] - c) - w.thickness / 2) < 0.5:
                u, v = sorted((a[1 - k], b[1 - k]))
                u, v = max(u, lo), min(v, hi)
                if v > u:
                    found += [u, v]
        return (min(found), max(found)) if found else (0.0, 0.0)

    def _apply_cuts(
        self, lv: _Level, walls: list[Wall], ops: list[Opening], wall_h: float
    ) -> tuple[list[Wall], list[Opening]]:
        """Take the corners left out off the level: walls past them are cut back or dropped, new outside walls
        run along them, doors on a shortened wall keep to what is left, and the rooms there get their windows
        again."""
        if not self.cuts:
            return walls, ops
        rooms = {s.id: s for s in lv.rooms}
        touched: set[str] = set()
        changed: dict[str, float] = {}  # wall id -> how far its start moved
        kept: list[Wall] = []
        for w in walls:
            seg: tuple[Point, Point] | None = (w.start, w.end)
            for corner, part, _ in self.cuts:
                if seg is not None:
                    seg = _clip(seg, self._region(corner, part, inner=not w.exterior))
            if seg is None:
                if w.exterior:
                    touched.update(w.spaces)
                changed[w.id] = math.nan
                continue
            if seg != (w.start, w.end):
                changed[w.id] = math.dist(w.start, seg[0])
                if w.exterior:
                    touched.update(w.spaces)
                w = w.model_copy(update={"start": _pt(seg[0]), "end": _pt(seg[1])})
            kept.append(w)
        n = [max(int(w.id.split(".W")[1]) for w in walls)]
        for corner, part, _ in self.cuts:
            for w in self._cut_walls(lv, n, corner, part, wall_h):
                kept.append(w)
                touched.update(w.spaces)
        by_id = {w.id: w for w in kept}
        end = self.p["opening_end_clearance"]
        out: list[Opening] = []
        lost_entrance: list[Opening] = []
        for o in ops:
            if o.kind == "window" and o.connects and o.connects[0] in touched:
                continue  # the room gets its windows again below
            if o.wall not in changed:
                out.append(o)
                continue
            w2 = by_id.get(o.wall)
            length = math.dist(w2.start, w2.end) if w2 is not None else 0.0
            off = o.offset - (changed[o.wall] if w2 is not None else 0.0)
            if w2 is not None and end <= off - o.width / 2 and off + o.width / 2 <= length - end:
                out.append(o.model_copy(update={"offset": round(off, 1)}))
            elif o.kind == "entrance":
                lost_entrance.append(o)
            elif o.kind == "door":
                if w2 is None or length < o.width + 2 * end:
                    names = " and ".join(rooms[r].name for r in o.connects if r in rooms)
                    raise LayoutError([f"the corner left out leaves no wall for the door between {names}"])
                out.append(o.model_copy(update={"offset": round(length / 2, 1)}))
        no = [max((int(o.id.split(".")[1][1:]) for o in ops), default=0)]

        def segments(s: _Slot) -> list[tuple[Wall, float, float]]:
            segs = [(w, *self._extent(s, w)) for w in kept if w.exterior and s.id in w.spaces]
            return [g for g in segs if g[2] - g[1] > 0]

        for rid in sorted(touched):
            if rid in rooms:
                out += self._windows(lv, no, rooms[rid], segments(rooms[rid]))
        for o in lost_entrance:
            s = rooms[o.connects[0]]
            segs = sorted(segments(s), key=lambda g: g[1] - g[2])
            if not segs:
                raise LayoutError([f"the corner left out leaves {s.name} no outside wall for the entrance"])
            wall, a, b = segs[0]
            out.append(
                self._opening(
                    lv,
                    no,
                    wall,
                    "entrance",
                    a + end + o.width / 2,
                    o.width,
                    [s],
                    ("entrance_door_width", "door_height", "opening_end_clearance"),
                )
            )
            self.flag(
                "ENTRANCE_MOVED",
                f"The entrance is on another outside wall of {s.name}: its corner is left out",
                severity="info",
            )
        return kept, out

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
                got = s.area() / 1e6
                if got < s.target_m2 * (1 - tol):
                    self.flag(
                        "TARGET_AREA_NOT_MET",
                        f"{s.name} is {got:.1f} m², below the {s.target_m2:g} m² asked for",
                        handle=f"rooms[{s.index}]",
                    )
