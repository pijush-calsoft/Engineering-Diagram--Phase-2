"""Block 4 bracket template (plan Phase 4 Generation task 1; OD-12 sheet-metal brackets; OD-68)."""

import io

import pytest

from edp_b1_parser import dxf
from edp_b2_interpretation import interpret
from edp_b4_generation import (
    TEMPLATES_BY_PACK,
    Generation,
    NoTemplateError,
    plan_bracket,
    plan_for,
    render_bracket,
    template_for,
)
from edp_contracts import Artifact, BlockRequest
from edp_contracts.artifacts.cad_script import CadScript
from edp_contracts.artifacts.design_graph import DesignGraph, DesignNode
from edp_eval.synth.dxf_writer import generate
from edp_eval.synth.labels import SyntheticLabel
from edp_eval.synth.profiles import PROFILES
from edp_fabric import FabricStore

# Template parameter -> the label's dimension target and parameter name.
TRACE = {
    "flange_a": "bracket.flange_a",
    "flange_b": "bracket.flange_b",
    "width": "bracket.width",
    "thickness": "bracket.thickness",
    "bend_radius": "bracket.bend_radius",
    "hole1_x": "hole1.x",
    "hole1_y": "hole1.y",
    "hole1_diameter": "hole1.diameter",
}
LABEL_PARAM = {
    "flange_a": "flange_a",
    "flange_b": "flange_b",
    "width": "width",
    "thickness": "thickness",
    "bend_radius": "bend_radius",
    "hole1_x": "hole_x",
    "hole1_y": "hole_y",
    "hole1_diameter": "hole_diameter",
}


def drawing(family: str, profile: str = "iso", seed: int = 1) -> tuple[bytes, SyntheticLabel]:
    doc, label = generate(PROFILES[profile], family, 0, seed)  # type: ignore[index, arg-type]
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode(), label


def graph_of(data: bytes) -> DesignGraph:
    geometry, _, _ = dxf.parse(data, "f", "c")
    return interpret(geometry)[0]


@pytest.mark.parametrize("profile", ["iso", "asme"])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_bracket_parameters_trace_to_their_drawing_dimensions(profile, seed):
    data, label = drawing("bracket", profile, seed)
    plan = plan_bracket(graph_of(data))
    k = 25.4 if label.units == "in" else 1.0
    handles = {d.target: d.handle for d in label.dimensions}
    assert [p.name for p in plan.params] == list(TRACE)
    for p in plan.params:
        assert p.source.handle == handles[TRACE[p.name]], p.name  # the very dimension on the drawing
        assert p.value == pytest.approx(label.parameters[LABEL_PARAM[p.name]] * k, abs=1e-9), p.name
    code = render_bracket(plan, "test")
    for p in plan.params:
        assert f"{p.name} = {p.value!r}" in code


def test_template_follows_the_part_and_the_pack():
    bracket = graph_of(drawing("bracket")[0])
    plate = graph_of(drawing("plate")[0])
    assert template_for(bracket) == "bracket" and template_for(plate) == "plate"
    assert TEMPLATES_BY_PACK["sheet_metal"] == ("bracket",)
    assert plan_for(bracket, "sheet_metal").template == "bracket"
    assert plan_for(plate, "construction").template == "plate"
    with pytest.raises(NoTemplateError, match="sheet_metal"):
        plan_for(bracket, "construction")  # the construction pack has no bracket template
    with pytest.raises(NoTemplateError, match="'sheet_metal' supports \\['bracket'\\]"):
        plan_for(plate, "sheet_metal")
    with pytest.raises(NoTemplateError, match="no template"):
        plan_for(bracket, "seat-structure")


def test_an_ambiguous_flange_height_stops_the_template():
    graph = graph_of(drawing("bracket")[0])
    extra = DesignNode(
        id="dim.FFF",
        kind="parameter",
        attributes={
            "name": "linear",
            "value": 12.0,
            "value_mm": 12.0,
            "association": "part_level",
            "dimensions": ["FFF"],
        },
        sources=graph.nodes[0].sources,
    )
    with pytest.raises(NoTemplateError, match="flange height"):
        plan_bracket(graph.model_copy(update={"nodes": [*graph.nodes, extra]}))


def test_a_hole_in_the_bend_stops_the_template():
    graph = graph_of(drawing("bracket")[0])
    nodes = [
        n.model_copy(update={"attributes": {**n.attributes, "value_mm": 1.0}}) if n.id == "hole1.x" else n
        for n in graph.nodes
    ]
    with pytest.raises(NoTemplateError, match="not on the flat"):
        plan_bracket(graph.model_copy(update={"nodes": nodes}))


def _graph_artifact(fabric: FabricStore, data: bytes) -> tuple[Artifact, str]:
    up = fabric.ingest("b.dxf", data, uploader="t")
    geometry, _, _ = dxf.parse(fabric.read(up.uri), up.file_id, up.commit)
    uri = fabric.write("r", "b2_interpretation", "dg.json", interpret(geometry)[0].model_dump_json().encode())
    return Artifact(
        kind="design_graph", uri=uri, schema_version="0.1.0", sources=up.as_artifact().sources
    ), uri


def test_block_generates_a_bracket_only_in_the_sheet_metal_pack(tmp_path):
    fabric = FabricStore(tmp_path / "fabric")
    art, uri = _graph_artifact(fabric, drawing("bracket")[0])
    block = Generation(fabric)
    ok = block.run(BlockRequest(run_id="r", inputs=[art], params={"domain_pack": "sheet_metal"}))
    assert ok.status == "ok" and not ok.flags
    assert ok.metrics[uri]["template"] == "bracket-0.1.0" and ok.metrics[uri]["template_only"]
    script = CadScript.model_validate_json(fabric.read(ok.outputs[0].uri))
    assert "template bracket-0.1.0" in script.code
    assert all(p.source.handle for p in script.parameters)  # Phase 4 exit: 100 % parameters with locators
    other = block.run(BlockRequest(run_id="r2", inputs=[art], params={"domain_pack": "construction"}))
    assert other.status == "needs_review" and [f.code for f in other.flags] == ["NO_TEMPLATE"]
    assert other.outputs[0].uri.startswith("skipped://")


def test_thickness_override_reaches_the_bracket_script(tmp_path):
    fabric = FabricStore(tmp_path / "fabric")
    art, _ = _graph_artifact(fabric, drawing("bracket")[0])
    params = {"domain_pack": "sheet_metal", "overrides": {"thickness": 2.75}}
    result = Generation(fabric).run(BlockRequest(run_id="r", inputs=[art], params=params))
    assert result.status == "ok" and [f.code for f in result.flags] == ["PARAMETER_OVERRIDDEN"]
    script = CadScript.model_validate_json(fabric.read(result.outputs[0].uri))
    assert "thickness = 2.75" in script.code
