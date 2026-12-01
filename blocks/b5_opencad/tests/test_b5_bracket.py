"""Block 5 checks for sheet-metal brackets, and block 6 passing a bracket run through (OD-68)."""

import io

import pytest

from edp_b1_parser import dxf
from edp_b2_interpretation import interpret
from edp_b4_generation import Generation
from edp_b5_opencad import OpenCadAdapters, extents_for, probes_for, template_of
from edp_b6_solvers.block import SolverConnectors, part_family
from edp_contracts import Artifact, BlockRequest
from edp_contracts.artifacts.cad_script import CadScript
from edp_eval.synth.dxf_writer import generate
from edp_eval.synth.profiles import PROFILES
from edp_fabric import FabricStore

SHEET = {"domain_pack": "sheet_metal"}
BRACKET = {
    "flange_a": 55.0,
    "flange_b": 75.0,
    "width": 60.0,
    "thickness": 3.0,
    "bend_radius": 4.5,
    "hole1_x": 26.5,
    "hole1_y": 30.0,
    "hole1_diameter": 6.6,
}


def drawing(family: str, profile: str = "iso") -> bytes:
    doc, _ = generate(PROFILES[profile], family, 0, 1)  # type: ignore[index, arg-type]
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode()


def generated(tmp_path, profile: str = "iso"):
    """Blocks 1, 2 and 4 on a synthetic bracket drawing: fabric, design graph and cad_script artifacts."""
    fabric = FabricStore(tmp_path / "fabric")
    up = fabric.ingest("b.dxf", drawing("bracket", profile), uploader="t")
    geometry, _, _ = dxf.parse(fabric.read(up.uri), up.file_id, up.commit)
    uri = fabric.write("r", "b2_interpretation", "dg.json", interpret(geometry)[0].model_dump_json().encode())
    graph = Artifact(kind="design_graph", uri=uri, schema_version="0.1.0", sources=up.as_artifact().sources)
    r4 = Generation(fabric).run(BlockRequest(run_id="r", inputs=[graph], params=SHEET))
    assert r4.status == "ok", r4.flags
    return fabric, graph, r4.outputs[0]


def test_bracket_checks_cover_outline_thickness_bend_and_holes():
    assert (
        template_of(BRACKET) == "bracket"
        and template_of({"length": 1, "width": 1, "thickness": 1}) == "plate"
    )
    assert extents_for(BRACKET) == [("flange_b", 0), ("width", 1), ("flange_a", 2)]
    probes = probes_for(BRACKET)
    assert [p["feature"] for p in probes] == ["thickness"] * 4 + ["bend"] * 4 + ["hole1"] * 3
    assert [p["expect_inside"] for p in probes[4:8]] == [False, True, True, False]
    # Bend probes lie on the 45-degree line through the bend centre (7.5, 7.5).
    for p in probes[4:8]:
        x, _, z = p["point"]
        assert x == pytest.approx(z) and x < 7.5
    # A hole where flange B's thickness would be probed moves that probe off the bore.
    over = probes_for({**BRACKET, "hole1_x": 41.25, "hole1_y": 30.0})
    x, y, _ = over[0]["point"]
    assert ((x - 41.25) ** 2 + (y - 30.0) ** 2) ** 0.5 > 3.3 + 0.25


@pytest.mark.parametrize("profile", ["iso", "asme"])
def test_generated_bracket_is_valid_and_matches_the_drawing(tmp_path, profile):
    fabric, _, script_art = generated(tmp_path, profile)
    result = OpenCadAdapters(fabric).run(BlockRequest(run_id="r", inputs=[script_art], params=SHEET))
    assert result.status == "ok", result.flags
    m = result.metrics[script_art.uri]
    assert m["valid_solid"] and m["features_within_tolerance"] == 1.0
    assert len(m["checks"]) == 3 + 4 + 4 + 3  # outline, thickness, bend, one hole
    assert fabric.read(result.outputs[0].uri).startswith(b"ISO-10303-21")


def test_a_bracket_with_a_sharp_bend_is_flagged_at_the_bend_radius(tmp_path):
    fabric, _, script_art = generated(tmp_path)
    script = CadScript.model_validate_json(fabric.read(script_art.uri))
    values = {p.name: p.value for p in script.parameters}
    sharp = (
        "import cadquery as cq\n"
        f"result = cq.Workplane('XY').box({values['flange_b']}, {values['width']}, {values['thickness']}, "
        "centered=False)\n"
        f"result = result.union(cq.Workplane('XY').box({values['thickness']}, {values['width']}, "
        f"{values['flange_a']}, centered=False))\n"
        f"result = result.cut(cq.Workplane('XY').center({values['hole1_x']}, {values['hole1_y']})"
        f".circle({values['hole1_diameter']} / 2).extrude(20).translate((0, 0, -1)))\n"
    )
    uri = fabric.write(
        "r",
        "b4_generation",
        "sharp.json",
        script.model_copy(update={"code": sharp}).model_dump_json().encode(),
    )
    art = script_art.model_copy(update={"uri": uri})
    result = OpenCadAdapters(fabric).run(BlockRequest(run_id="r", inputs=[art], params=SHEET))
    assert result.status == "needs_review"
    bend_flags = [f for f in result.flags if f.code == "DIMENSION_MISMATCH" and f.message.startswith("bend:")]
    radius = next(p for p in script.parameters if p.name == "bend_radius")
    assert bend_flags and all(f.target == radius.source for f in bend_flags)  # points at the R dimension
    assert result.metrics[uri]["valid_solid"]  # a valid solid, but not the drawn one


def test_block6_takes_the_family_from_the_part_and_passes_a_bracket_through(tmp_path):
    fabric, graph_art, script_art = generated(tmp_path)
    r5 = OpenCadAdapters(fabric).run(BlockRequest(run_id="r", inputs=[script_art], params=SHEET))
    from edp_contracts.artifacts.design_graph import DesignGraph

    graph = DesignGraph.model_validate_json(fabric.read(graph_art.uri))
    assert part_family(graph, "sheet_metal") == "bracket" and part_family(graph, "construction") == "bracket"
    block6 = SolverConnectors(fabric)
    for pack in ("sheet_metal", "construction"):  # construction's uplift case is for base plates only
        r6 = block6.run(
            BlockRequest(run_id="r", inputs=[r5.outputs[0], graph_art], params={"domain_pack": pack})
        )
        assert r6.status == "ok"
        assert [f.code for f in r6.flags] == ["SKIPPED"] and r6.flags[0].severity == "info"
        assert f"pack {pack!r} applies to bracket" in r6.flags[0].message
        assert all(o.uri.startswith("skipped://") for o in r6.outputs)


def test_block6_still_calls_a_flat_plate_a_base_plate_in_the_construction_pack():
    from edp_contracts.artifacts.design_graph import DesignGraph

    geometry, _, _ = dxf.parse(drawing("plate"), "f", "c")
    graph: DesignGraph = interpret(geometry)[0]
    assert part_family(graph, "construction") == "base_plate"
    assert part_family(graph, "sheet_metal") == "plate"
