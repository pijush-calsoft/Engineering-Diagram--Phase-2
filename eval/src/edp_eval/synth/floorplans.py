"""Synthetic floor-plan drawings with exact labels (floor-plan phase C; OD-7, OD-79, OD-82).

Random briefs are laid out by ``edp_floorplan.layout`` (the label is that plan), then drawn in one of three
styles so the reader is not only tested on the platform's own drawings:

- ``A``: the platform's own writer (``edp_floorplan.drawing``): filled wall outlines, layers ``A-WALL``,
  ``A-DOOR``, ``A-GLAZ``, ``A-AREA-IDEN``, millimetres.
- ``B``: plain drafting: walls as two face lines with end caps on ``WALLS``, doors as arc and leaf on
  ``DOORS``, windows as two lines on ``WINDOWS``, room names and areas as separate ``TEXT`` on ``ROOMS``;
  metres (``$INSUNITS`` 6).
- ``C``: as B, but doors are block inserts on ``A-DOOR`` and the drawing states no units (millimetres).

Synthetic data only (OD-7): no real drawings or client data.

Usage: ``uv run python -m edp_eval.synth --floorplans N --seed S --out DIR --uri-prefix s3://...``
"""

import io
import json
import math
import random
from pathlib import Path

import ezdxf

from edp_contracts import SourceLocator
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief, Wall
from edp_floorplan import LayoutError, layout, load_layout, write_dxf
from edp_floorplan.geometry import axis, centroid, openings_by_wall, solid_runs

PREFIX = "fp-"
STYLES = ("A", "B", "C")
GAP = 4000.0  # mm between level plans on the sheet


def random_brief(rng: random.Random, n: int) -> dict:
    levels = 2 if rng.random() < 0.3 else 1
    rooms: list[dict] = [{"name": "Living room", "type": "living", "area_m2": rng.choice([18, 20, 24, 28])}]
    rooms.append({"name": "Kitchen", "type": "kitchen", "area_m2": rng.choice([8, 10, 12])})
    if rng.random() < 0.4:
        rooms.append({"name": "Dining", "type": "dining", "area_m2": rng.choice([8, 10])})
    upstairs = 1 if levels == 2 else 0
    beds = rng.randint(1, 3)
    for i in range(beds):
        rooms.append(
            {
                "name": f"Bedroom {i + 1}",
                "type": "bedroom",
                "area_m2": rng.choice([9, 11, 13]),
                "level": upstairs,
            }
        )
    rooms.append(
        {"name": "Bathroom", "type": "bathroom", "area_m2": rng.choice([4, 5, 6]), "level": upstairs}
    )
    if levels == 2 or rng.random() < 0.3:
        rooms.append({"name": "WC", "type": "wc", "area_m2": 2})
    if rng.random() < 0.3:
        rooms.append({"name": "Study", "type": "study", "area_m2": 7, "level": upstairs})
    for r in rooms:
        if rng.random() < 0.25:
            r["side"] = rng.choice(["north", "south"])
    return {
        "name": f"Synthetic plan {n:03d}",
        "footprint_width_m": rng.choice([8, 9, 10, 11, 12, 13, 14]),
        "footprint_depth_m": rng.choice([7, 8, 9, 10, 11]),
        "levels": levels,
        "entrance_side": rng.choice(["west", "east", "south"]),
        "rooms": rooms,
    }


def plain_dxf(plan: FloorPlan, metres: bool, door_blocks: bool, state_units: bool) -> bytes:
    """Styles B and C: face lines, arcs, plain text; no hatches, no dimensions."""
    doc = ezdxf.new("R2010")
    if state_units:
        doc.header["$INSUNITS"] = 6 if metres else 4
    else:
        doc.header["$INSUNITS"] = 0
    k = 0.001 if metres else 1.0
    for layer in ("WALLS", "DOORS", "WINDOWS", "ROOMS", "TITLE", "A-DOOR"):
        doc.layers.add(layer)
    if door_blocks:
        blk = doc.blocks.new("DOOR900")
        blk.add_line((0, 0), (0, 1), dxfattribs={"layer": "0"})
        blk.add_arc((0, 0), 1, 0, 90, dxfattribs={"layer": "0"})
    msp = doc.modelspace()
    width, _ = plan.footprint
    by_wall = openings_by_wall(plan)
    rooms = {r.id: r for r in plan.rooms}

    def P(p: tuple[float, float], dx: float) -> tuple[float, float]:
        return ((p[0] + dx) * k, p[1] * k)

    for lv in plan.levels:
        dx = lv.index * (width + GAP)
        for w in (w for w in plan.walls if w.level == lv.index):
            _wall_lines(msp, w, by_wall.get(w.id, []), dx, P)
            a = axis(w)
            t = w.thickness / 2
            for o in by_wall.get(w.id, []):
                u0, u1 = o.offset - o.width / 2, o.offset + o.width / 2
                if o.kind == "window":
                    for v in (-t, t):
                        msp.add_line(P(a.at(u0, v), dx), P(a.at(u1, v), dx), dxfattribs={"layer": "WINDOWS"})
                    continue
                room = rooms.get(o.connects[0]) if o.connects else None
                side = 1.0
                if room is not None:
                    cx, cy = centroid(room.polygon)
                    mx, my = a.at(o.offset)
                    side = 1.0 if (cx - mx) * a.normal[0] + (cy - my) * a.normal[1] > 0 else -1.0
                hinge = a.at(u0, t * side)
                tip = a.at(u0, t * side + side * o.width)
                closed = a.at(u1, t * side)
                start = math.degrees(math.atan2(tip[1] - hinge[1], tip[0] - hinge[0]))
                end = math.degrees(math.atan2(closed[1] - hinge[1], closed[0] - hinge[0]))
                if (end - start) % 360 > 180:
                    start, end = end, start
                if door_blocks:
                    ref = msp.add_blockref("DOOR900", P(hinge, dx), dxfattribs={"layer": "A-DOOR"})
                    ref.dxf.xscale = ref.dxf.yscale = o.width * k
                    ref.dxf.rotation = start
                else:
                    msp.add_line(P(hinge, dx), P(tip, dx), dxfattribs={"layer": "DOORS"})
                    msp.add_arc(P(hinge, dx), o.width * k, start, end, dxfattribs={"layer": "DOORS"})
        for r in (r for r in plan.rooms if r.level == lv.index):
            cx, cy = centroid(r.polygon)
            msp.add_text(
                r.name, height=200 * k, dxfattribs={"layer": "ROOMS", "insert": P((cx - 600, cy + 100), dx)}
            )
            msp.add_text(
                f"{r.area_m2:.1f} m2",
                height=150 * k,
                dxfattribs={"layer": "ROOMS", "insert": P((cx - 400, cy - 250), dx)},
            )
        msp.add_text(
            f"{plan.name} - {lv.name}",
            height=300 * k,
            dxfattribs={"layer": "TITLE", "insert": P((0, -2600), dx)},
        )
    out = io.StringIO()
    doc.write(out)
    return out.getvalue().encode("utf-8")


def _wall_lines(msp, w: Wall, ops, dx: float, P) -> None:  # noqa: ANN001 - ezdxf layout and a point mapper
    a = axis(w)
    t = w.thickness / 2
    for u0, u1 in solid_runs(w, ops):
        for v in (-t, t):
            msp.add_line(P(a.at(u0, v), dx), P(a.at(u1, v), dx), dxfattribs={"layer": "WALLS"})
        for u in (u0, u1):
            msp.add_line(P(a.at(u, -t), dx), P(a.at(u, t), dx), dxfattribs={"layer": "WALLS"})


def write_floorplan_set(out: Path, count: int, seed: int, uri_prefix: str) -> list[str]:
    """``count`` drawings ``fp-<style>-NNN.dxf`` and their labels ``.json`` (the plan), plus a manifest."""
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    pack = load_layout()
    src = SourceLocator(file_id="synthetic", version=str(seed), confidence=1.0)
    ids: list[str] = []
    n = 0
    tries = 0
    while len(ids) < count:
        tries += 1
        if tries > count * 20:
            raise RuntimeError("could not lay out enough random briefs")
        brief = PlanBrief.model_validate(random_brief(rng, n))
        try:
            plan, _ = layout(brief, pack, src)
        except LayoutError:
            continue
        style = STYLES[n % len(STYLES)]
        name = f"{PREFIX}{style.lower()}-{n:03d}"
        if style == "A":
            data, _ = write_dxf(plan)
        elif style == "B":
            data = plain_dxf(plan, metres=True, door_blocks=False, state_units=True)
        else:
            data = plain_dxf(plan, metres=False, door_blocks=True, state_units=False)
        (out / f"{name}.dxf").write_bytes(data)
        label = {
            "style": style,
            "plan": json.loads(plan.model_dump_json()),
            "brief": json.loads(brief.model_dump_json()),
        }
        (out / f"{name}.json").write_text(json.dumps(label, indent=1), encoding="utf-8")
        ids.append(name)
        n += 1
    manifest = {
        "set": "floorplans",
        "seed": seed,
        "count": count,
        "uri_prefix": uri_prefix,
        "styles": {s: sum(1 for i in ids if i.startswith(f"{PREFIX}{s.lower()}-")) for s in STYLES},
        "drawings": ids,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return ids
