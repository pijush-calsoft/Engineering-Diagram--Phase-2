import io
import json

import ezdxf
import pytest

from edp_contracts import Artifact, BlockRequest, SourceLocator
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief
from edp_eval.suites.floorplan_read import run as read_suite
from edp_eval.synth.floorplans import plain_dxf, write_floorplan_set
from edp_floorplan import FloorPlanRead, layout, load_layout, write_dxf
from edp_floorplan.pack import load_json
from edp_floorplan.read import Piece, ReadError, _turn_short_pieces, read_dxf, room_type

SRC = SourceLocator(file_id="brief", version="v", confidence=1.0)
HOUSE = {
    "name": "house",
    "footprint_width_m": 10,
    "footprint_depth_m": 9,
    "levels": 2,
    "entrance_side": "south",
    "rooms": [
        {"name": "Living room", "type": "living", "area_m2": 32, "side": "south"},
        {"name": "Dining", "type": "dining"},
        {"name": "WC", "type": "wc"},
        {"name": "Bedroom 1", "type": "bedroom", "level": 1},
        {"name": "Bedroom 2", "type": "bedroom", "level": 1},
        {"name": "Bathroom", "type": "bathroom", "level": 1},
    ],
}


def truth() -> FloorPlan:
    return layout(PlanBrief.model_validate(HOUSE), load_layout(), SRC)[0]


def read(data: bytes):  # noqa: ANN201
    return read_dxf(data, "drawing-sha", "commit-1", load_json("residential", "reading.json"), load_layout())


def compare(t: FloorPlan, got: FloorPlan) -> None:
    assert got.footprint == pytest.approx(t.footprint, abs=1.0)
    assert len(got.levels) == len(t.levels)
    want = {(r.level, r.name): r for r in t.rooms}
    have = {(r.level, r.name): r for r in got.rooms}
    assert set(have) == set(want)
    for k, r in want.items():
        assert have[k].area_m2 == pytest.approx(r.area_m2, abs=0.1), k
        assert have[k].type == r.type, k
    kinds = lambda p: sorted(o.kind for o in p.openings)  # noqa: E731
    assert kinds(got) == kinds(t)


@pytest.mark.parametrize(
    "style",
    ["own", "lines_metres", "blocks_no_units"],
)
def test_reads_back_the_plan_in_every_drawing_style(style):
    t = truth()
    if style == "own":
        data, _ = write_dxf(t)
    elif style == "lines_metres":
        data = plain_dxf(t, metres=True, door_blocks=False, state_units=True)
    else:
        data = plain_dxf(t, metres=False, door_blocks=True, state_units=False)
    res = read(data)
    compare(t, res.plan)
    codes = {f.code for f in res.flags}
    assert "HEIGHTS_ASSUMED" in codes
    assert ("UNITS_INFERRED" in codes) == (style == "blocks_no_units")


def test_every_element_points_back_into_the_drawing():
    data, handles = write_dxf(truth())
    plan = read(data).plan
    doc = ezdxf.read(io.StringIO(data.decode()))
    present = {e.dxf.handle for e in doc.modelspace()}
    for el in [*plan.walls, *plan.openings, *plan.rooms]:
        src = el.sources[0]
        assert src.file_id == "drawing-sha" and src.version == "commit-1"
        assert src.handle and set(src.handle.split(",")) <= present, el.id
    # Heights are not on a plan: they cite the pack, with low confidence.
    assert plan.levels[0].sources[1].confidence == 0.5


def test_doors_join_the_right_rooms_and_the_entrance_opens_outside():
    plan = read(write_dxf(truth())[0]).plan
    names = {r.id: r.name for r in plan.rooms}
    doors = {tuple(sorted(names[c] for c in o.connects)) for o in plan.openings if o.kind == "door"}
    assert ("Bedroom 1", "Hall") in doors and ("Dining", "Hall") in doors
    entrance = [o for o in plan.openings if o.kind == "entrance"]
    assert len(entrance) == 1 and [names[c] for c in entrance[0].connects] == ["Living room"]
    assert sum(1 for w in plan.walls if w.exterior) >= 8


def test_a_drawing_without_walls_is_refused_with_its_layers():
    doc = ezdxf.new()
    doc.modelspace().add_line((0, 0), (1000, 0), dxfattribs={"layer": "OUTLINE"})
    out = io.StringIO()
    doc.write(out)
    with pytest.raises(ReadError, match="OUTLINE"):
        read(out.getvalue().encode())
    with pytest.raises(ReadError):
        read(b"not a drawing")


def test_room_types_from_names():
    reading = load_json("residential", "reading.json")
    assert room_type("Master bedroom", reading) == "bedroom"
    assert room_type("En-suite", reading) == "bathroom"
    assert room_type("Lounge", reading) == "living"
    assert room_type("Plant room", reading) == "other"


def test_a_name_with_no_enclosed_room_is_flagged():
    t = truth()
    data = plain_dxf(t, metres=False, door_blocks=False, state_units=True)
    doc = ezdxf.read(io.StringIO(data.decode()))
    outside = {"layer": "ROOMS", "insert": (-450, 2000)}  # just outside the wall
    doc.modelspace().add_text("Terrace", height=200, dxfattribs=outside)
    out = io.StringIO()
    doc.write(out)
    res = read(out.getvalue().encode())
    assert any(f.code == "LABEL_NOT_IN_ROOM" and "Terrace" in f.message for f in res.flags)


def test_synthetic_set_reads_completely(tmp_path):
    write_floorplan_set(tmp_path, 6, seed=11, uri_prefix="s3://test")
    summary = read_suite(tmp_path)["summary"]["all"]
    assert summary["read"] == 6 and summary["footprint_ok"] == 6
    assert summary["room_recall"] == 1.0 and summary["door_recall"] == 1.0 and summary["window_recall"] == 1.0
    assert summary["area_error_max_m2"] <= 0.1


def test_wall_lengths_and_openings_match_the_drawing(tmp_path):
    # Seed 2026 holds a window wider than the reading's merge gap (fp-a-000) and inner walls whose outline
    # runs into the outer wall: neither may split, stretch or add a wall.
    write_floorplan_set(tmp_path, 12, seed=2026, uri_prefix="s3://test")
    summary = read_suite(tmp_path)["summary"]["all"]
    assert summary["wall_length_ok"] == 12, summary["wall_length_error_max_mm"]
    assert summary["openings_off_wall"] == 0


class MemoryStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def read(self, uri: str) -> bytes:
        return self.files[uri]

    def write(self, run_id: str, block: str, name: str, data: bytes) -> str:
        uri = f"mem://{run_id}/{block}.{name}"
        self.files[uri] = data
        return uri


def test_read_block_writes_the_plan_and_stops_for_review():
    store = MemoryStore()
    store.files["mem://up/plan.dxf"] = write_dxf(truth())[0]
    loc = SourceLocator(file_id="sha-of-upload", version="c1", confidence=1.0)
    art = Artifact(kind="dxf", uri="mem://up/plan.dxf", schema_version="file", sources=[loc])
    res = FloorPlanRead(store).run(BlockRequest(run_id="r1", inputs=[art]))
    assert res.status == "needs_review"  # heights are assumed
    kinds = {a.kind: a for a in res.outputs}
    assert set(kinds) == {
        "floor_plan",
        "plan_model",
        "building_graph",
        "building_flows",
        "build_sequence",
        "design_intent",
        "domain_knowledge",
    }
    plan = FloorPlan.model_validate_json(store.files[kinds["floor_plan"].uri])
    assert plan.drawing_handles and all(plan.drawing_handles[r.id] for r in plan.rooms)
    assert res.metrics["read"]["rooms"] == len(plan.rooms)
    bad = Artifact(kind="dxf", uri="mem://up/bad.dxf", schema_version="file", sources=[loc])
    store.files["mem://up/bad.dxf"] = b"garbage"
    failed = FloorPlanRead(store).run(BlockRequest(run_id="r2", inputs=[bad]))
    assert failed.status == "failed" and failed.flags[0].code == "PLAN_NOT_READ"
    assert json.loads(store.files[kinds["plan_model"].uri])["positions"]


def drafted_house() -> bytes:
    """A plan drawn the way many CAD offices draw: everything inside one block, outside walls as an outer
    and an inner face outline, room names on a general text layer, a hatch layer under the walls, the sheet
    titles giving the scale, a ribbon window across a partition, an open-plan kitchen, and the stair
    only as UP / DN.
    Two levels side by side, 8 x 6 m, millimetres."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    blk = doc.blocks.new("HOUSE")

    def rect(x0, y0, x1, y1, layer):  # noqa: ANN001, ANN202
        blk.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True, dxfattribs={"layer": layer})

    for dx, names, title in (
        (0, [("LIVING", 2000, 1500), ("KITCHEN", 6000, 4500), ("WC", 1200, 4800)], "GROUND FLOOR  1:100"),
        (
            12000,
            [("BEDROOM 1", 2000, 1500), ("BEDROOM 2", 6000, 1500), ("LANDING", 4000, 4800)],
            "FIRST FLOOR  1:100",
        ),
    ):
        rect(dx, 0, dx + 8000, 6000, "A-WALL")  # outer face
        rect(dx + 250, 250, dx + 7750, 5750, "A-WALL")  # inner face: a 250 mm outside wall
        for k in range(40):  # hatch lines between the faces (not walls)
            blk.add_line(
                (dx + 50 + 190 * k, 0), (dx + 250 + 190 * k, 250), dxfattribs={"layer": "A-WALL-PATT"}
            )
        for name, x, y in names:
            blk.add_text(
                name,
                height=170,
                dxfattribs={
                    "layer": "A-TEXT",
                    "insert": (dx + x, y),
                    "halign": 1,
                    "align_point": (dx + x, y),
                },
            )
        blk.add_text(
            title,
            height=260,
            dxfattribs={
                "layer": "A-TEXT",
                "insert": (dx + 4000, -2000),
                "halign": 1,
                "align_point": (dx + 4000, -2000),
            },
        )
        for v in (75, 125, 175):  # a 6 m ribbon window along the south wall
            blk.add_line((dx + 1000, v), (dx + 7000, v), dxfattribs={"layer": "A-GLAZ"})
    # Ground floor: WC walled off (door), kitchen open to the living room; stair mark UP.
    rect(250, 3940, 2500, 4060, "A-WALL")
    rect(2440, 4060, 2560, 5750, "A-WALL")
    blk.add_arc((1300, 4060), 800, 0, 90, dxfattribs={"layer": "A-DOOR"})
    rect(250, 3940, 500, 4060, "A-WALL")
    blk.add_text(
        "UP",
        height=160,
        dxfattribs={"layer": "A-TEXT", "insert": (7000, 3000), "halign": 1, "align_point": (7000, 3000)},
    )
    # Entrance on the east wall.
    blk.add_arc((7750, 1500), 1000, 90, 180, dxfattribs={"layer": "A-DOOR"})
    # First floor: two bedrooms split by a partition under the ribbon window, landing to the north.
    rect(12250, 3940, 15000, 4060, "A-WALL")
    rect(15800, 3940, 16900, 4060, "A-WALL")
    rect(17700, 3940, 19750, 4060, "A-WALL")
    rect(15940, 250, 16060, 3940, "A-WALL")
    blk.add_arc((15000, 4060), 800, 0, 90, dxfattribs={"layer": "A-DOOR"})
    blk.add_arc((16900, 4060), 800, 0, 90, dxfattribs={"layer": "A-DOOR"})
    blk.add_text(
        "DN",
        height=160,
        dxfattribs={"layer": "A-TEXT", "insert": (19000, 5000), "halign": 1, "align_point": (19000, 5000)},
    )
    doc.modelspace().add_blockref("HOUSE", (0, 0))
    out = io.StringIO()
    doc.write(out)
    return out.getvalue().encode()


def test_reads_an_office_style_drawing():
    from edp_floorplan.pack import load_json as pack_json
    from edp_floorplan.rules import check_rules

    res = read(drafted_house())
    plan = res.plan
    assert plan.footprint == pytest.approx((8000.0, 6000.0), abs=1.0)  # outer and inner faces paired
    assert [lv.name for lv in plan.levels] == ["Ground floor", "First floor"]  # from the scale titles
    rooms = {(r.level, r.name): r for r in plan.rooms}
    assert set(rooms) == {
        (0, "LIVING"),
        (0, "KITCHEN"),
        (0, "WC"),
        (1, "BEDROOM 1"),
        (1, "BEDROOM 2"),
        (1, "LANDING"),
    }
    assert sum(1 for w in plan.walls if w.exterior and w.level == 0) == 4 and all(
        w.thickness < 300 for w in plan.walls
    )
    codes = {f.code for f in res.flags}
    assert {"ROOMS_OPEN", "STAIR_FROM_MARKS", "HEIGHTS_ASSUMED"} <= codes
    # The open-plan kitchen and living room share one space: linked, outlines that match their areas.
    names = {r.id: r.name for r in plan.rooms}
    links = {frozenset((names[a], names[b])) for a, b in plan.open_links}
    assert frozenset(("LIVING", "KITCHEN")) in links
    assert any(
        {names[a], names[b]} == {"LIVING", "LANDING"} or {names[a], names[b]} == {"KITCHEN", "LANDING"}
        for a, b in plan.open_links
    )
    for r in plan.rooms:
        p = r.polygon
        area = (
            abs(
                sum(
                    p[k][0] * p[(k + 1) % len(p)][1] - p[(k + 1) % len(p)][0] * p[k][1] for k in range(len(p))
                )
            )
            / 2e6
        )
        assert area == pytest.approx(r.area_m2, abs=0.05), r.name
    # The ribbon window lights both bedrooms; the entrance opens into the open-plan space.
    lit = [names[c] for o in plan.openings if o.kind == "window" and o.level == 1 for c in o.connects]
    assert "BEDROOM 1" in lit and "BEDROOM 2" in lit
    entrance = [names[c] for o in plan.openings if o.kind == "entrance" for c in o.connects]
    assert entrance and entrance[0] in ("LIVING", "KITCHEN")
    # With the open-plan and stair links, every room is reached from the entrance; both levels have a stair.
    checks = check_rules(plan, pack_json("residential", "rules.json"), "mem://plan")
    failed = {r.rule for r in checks.results if not r.passed}
    assert not ({"access.reachable", "access.stair", "access.bedroom_private"} & failed), failed


def _drafted_with(*texts: tuple[str, float, float, str]) -> bytes:
    """The office-style house with extra texts in its block: (text, x, y, layer)."""
    doc = ezdxf.read(io.StringIO(drafted_house().decode()))
    blk = doc.blocks.get("HOUSE")
    for text, x, y, layer in texts:
        blk.add_text(
            text,
            height=170,
            dxfattribs={"layer": layer, "insert": (x, y), "halign": 1, "align_point": (x, y)},
        )
    out = io.StringIO()
    doc.write(out)
    return out.getvalue().encode()


def _ground(res):  # noqa: ANN001, ANN202
    return {r.name: r.area_m2 for r in res.plan.rooms if r.level == 0}


def test_stray_texts_do_not_make_or_split_rooms():
    base = _ground(read(drafted_house()))
    # The same name twice, a name on two lines, a level note, a fall note with a scale: rooms unchanged.
    res = read(
        _drafted_with(
            ("KITCHEN", 6000, 4300, "A-TEXT"),
            ("ROOM", 2000, 1250, "A-TEXT"),
            ("FFL +0.150", 3000, 2500, "0"),
            ("FALL 1:40", 1200, 4400, "A-TEXT"),
        )
    )
    got = _ground(res)
    assert set(got) == {"LIVING ROOM", "KITCHEN", "WC"}
    # The open space is still split between its two names only (the joined name's centre moves the split).
    assert got["KITCHEN"] + got["LIVING ROOM"] == pytest.approx(base["KITCHEN"] + base["LIVING"], abs=0.01)
    assert got["WC"] == pytest.approx(base["WC"], abs=0.01)
    assert [lv.name for lv in res.plan.levels] == ["Ground floor", "First floor"]
    assert "LABEL_REPEATED" in {f.code for f in res.flags}


def test_several_stair_marks_are_flagged_and_all_linked():
    res = read(_drafted_with(("UP", 1200, 4800, "A-TEXT")))
    names = {r.id: r.name for r in res.plan.rooms}
    stair = {(names[a], names[b]) for a, b in res.plan.open_links if names[a] != names[b]}
    assert ("WC", "LANDING") in stair and "STAIR_MARKS_SEVERAL" in {f.code for f in res.flags}


def test_a_plan_drawn_at_an_angle_is_read_square():
    from ezdxf.math import Matrix44

    doc = ezdxf.read(io.StringIO(drafted_house().decode()))
    for ins in list(doc.modelspace().query("INSERT")):
        ins.explode()
    m = Matrix44.chain(Matrix44.z_rotate(0.3), Matrix44.translate(250000, -90000, 0))
    for e in doc.modelspace():
        e.transform(m)
    out = io.StringIO()
    doc.write(out)
    res = read(out.getvalue().encode())
    assert res.plan.footprint == pytest.approx((8000.0, 6000.0), abs=60.0)
    assert {r.name for r in res.plan.rooms} == {r.name for r in read(drafted_house()).plan.rooms}
    assert "PLAN_ROTATED" in {f.code for f in res.flags}


def test_outline_keeps_cells_that_touch_at_a_corner():
    import numpy as np

    from edp_floorplan.read import outline

    mask = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 0]], dtype=bool)
    p = outline(mask, 0.0, 0.0, 1.0)
    area = (
        abs(sum(p[k][0] * p[(k + 1) % len(p)][1] - p[(k + 1) % len(p)][0] * p[k][1] for k in range(len(p))))
        / 2
    )
    assert area == pytest.approx(7.0)


def test_a_short_stretch_of_wall_between_openings_is_read_along_its_wall():
    # Outer wall 300 thick along y = 150; between a door and a window a 150 x 300 block of it, which read
    # along its short side would be a 150-thick wall across the outer one.
    wall = Piece("h", 150.0, 0.0, 450.0, 300.0, ["a"])
    block = Piece("v", 1525.0, 0.0, 300.0, 150.0, ["b"])
    inner = Piece("v", 3000.0, 300.0, 4000.0, 150.0, ["c"])  # a real 150 wall: no 300 wall in its line
    out = _turn_short_pieces([wall, block, inner], 60.0, 600.0)
    assert out[1] == Piece("h", 150.0, 1450.0, 1600.0, 300.0, ["b"])
    assert out[0] is wall and out[2] is inner
