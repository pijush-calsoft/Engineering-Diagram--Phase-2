"""Template library for block 4 (plan Phase 4 Generation task 1: template first, LLM second;
deck slide 47: "Template zoo: versioned part templates in Git").

A template turns a design graph into an editable CadQuery script. The script starts with a
named-parameter block, one line per parameter, and every parameter traces to the design-graph
node it came from, so each value carries the drawing's source locator (plan principle 1;
Phase 4 exit criterion: parameters with source locators 100 %).

Two templates, for the R1 part families the plan recommends (plan Phase 0 task 3, "prismatic
machined parts and sheet-metal brackets"; OD-12):

- ``plate``: flat plates with through holes and an optional slot: the generic ``plate`` family
  and the construction ``base_plate`` family. Model millimetres: x along the length, y along the
  width, z through the thickness, origin at the plan view's bottom-left corner (the datum the
  drawing dimensions hole positions from).
- ``bracket``: sheet-metal L-brackets with one bend and through holes in the horizontal flange.
  Model millimetres: x along the horizontal flange from the outer back face, y along the width,
  z up the upright flange; the outer back face and the underside meet at the origin. The plan
  view's datum corner is the outer back face, so hole x and y map straight onto the model.

A run uses only the templates its domain pack lists (``TEMPLATES_BY_PACK``; ADR-0010, OD-68).
"""

from dataclasses import dataclass, field

from edp_contracts import SourceLocator
from edp_contracts.artifacts.design_graph import DesignGraph, DesignNode
from edp_kit.readings import live_features

PLATE_TEMPLATE_VERSION = "plate-0.1.0"
BRACKET_TEMPLATE_VERSION = "bracket-0.1.0"
TEMPLATE_VERSION = PLATE_TEMPLATE_VERSION  # the first template's version (kept for existing callers)
TEMPLATE_VERSIONS = {"plate": PLATE_TEMPLATE_VERSION, "bracket": BRACKET_TEMPLATE_VERSION}

# Templates a domain pack supports (ADR-0010; OD-68). The construction pack covers column base
# plates (OD-55), which the plate template draws; the sheet-metal pack covers L-brackets. A pack
# not listed here supports no template: block 4 flags NO_TEMPLATE for a person. Where this list
# should live (block 4 or a pack manifest file) is part of OD-68.
TEMPLATES_BY_PACK: dict[str, tuple[str, ...]] = {
    "construction": ("plate",),
    "sheet_metal": ("bracket",),
}

_LINEAR = ("linear", "aligned")


class NoTemplateError(ValueError):
    """The design graph does not match any template the run may use (the LLM path is not built yet)."""


@dataclass
class Param:
    name: str
    value: float
    source: SourceLocator
    comment: str


@dataclass
class Plan:
    template: str
    params: list[Param] = field(default_factory=list)
    holes: list[tuple[str, str, str]] = field(default_factory=list)  # parameter names: x, y, diameter
    slot: tuple[str, str] | None = None  # parameter names: length, width

    @property
    def version(self) -> str:
        return TEMPLATE_VERSIONS[self.template]

    def value(self, name: str) -> float:
        return next(p.value for p in self.params if p.name == name)


def _mm(node: DesignNode) -> float:
    value = node.attributes.get("value_mm")
    if value is None:
        raise NoTemplateError(f"{node.id}: value has no millimetre conversion (units unknown)")
    return float(value)


def _source(node: DesignNode) -> SourceLocator:
    if not node.sources:
        raise NoTemplateError(f"{node.id}: parameter has no source locator")
    return node.sources[0]


def _features(graph: DesignGraph, kind: str) -> list[DesignNode]:
    return sorted((n for n in live_features(graph) if n.feature_type == kind), key=lambda n: n.id)


def _children(graph: DesignGraph) -> dict[str, dict[str, DesignNode]]:
    nodes = {n.id: n for n in graph.nodes}
    children: dict[str, dict[str, DesignNode]] = {}
    for e in graph.edges:
        if e.relation == "has_parameter":
            child = nodes[e.target]
            children.setdefault(e.source, {})[str(child.attributes.get("name"))] = child
    return children


def _outline(graph: DesignGraph, roles: tuple[str, ...]) -> dict[str, DesignNode]:
    """Part-level dimensions block 2 names as the outline size (attribute ``role``)."""
    outline: dict[str, DesignNode] = {}
    for n in graph.nodes:
        role = n.attributes.get("role")
        if n.kind == "parameter" and role in roles:
            outline.setdefault(str(role), n)
    missing = sorted(set(roles) - set(outline))
    if missing:
        raise NoTemplateError(f"outline size not found on the drawing: {', '.join(missing)}")
    return outline


def _add_holes(plan: Plan, graph: DesignGraph, children: dict[str, dict[str, DesignNode]]) -> None:
    for h in _features(graph, "hole"):
        kids = children.get(h.id, {})
        if not {"diameter", "x", "y"} <= set(kids):
            raise NoTemplateError(f"{h.id}: needs diameter, x and y (has {sorted(kids)})")
        names = []
        for key in ("x", "y", "diameter"):
            name = f"{h.id}_{key}"
            node = kids[key]
            plan.params.append(Param(name, _mm(node), _source(node), f"{h.id} {key}, from {node.id}"))
            names.append(name)
        plan.holes.append((names[0], names[1], names[2]))


def template_for(graph: DesignGraph) -> str:
    """The template a part's shape needs: a bend makes it a sheet-metal bracket, else a flat plate."""
    return "bracket" if _features(graph, "bend") else "plate"


def plan_for(graph: DesignGraph, domain_pack: str) -> Plan:
    """Match the template the part needs, if the run's domain pack supports it (ADR-0010, OD-68)."""
    template = template_for(graph)
    allowed = TEMPLATES_BY_PACK.get(domain_pack, ())
    if template not in allowed:
        what = "a bent sheet-metal part" if template == "bracket" else "a flat plate"
        others = sorted(p for p, ts in TEMPLATES_BY_PACK.items() if template in ts)
        raise NoTemplateError(
            f"the part is {what} (template {template!r}); domain pack {domain_pack!r} supports "
            f"{list(allowed) or 'no template'}" + (f"; pack {others[0]!r} has it" if others else "")
        )
    return plan_bracket(graph) if template == "bracket" else plan_plate(graph)


def render(plan: Plan, header: str) -> str:
    return render_bracket(plan, header) if plan.template == "bracket" else render_plate(plan, header)


# --- plate -------------------------------------------------------------------------------------


def plan_plate(graph: DesignGraph) -> Plan:
    """Match the ``plate`` template, or raise ``NoTemplateError`` with the reason."""
    if _features(graph, "bend"):
        raise NoTemplateError("the part has a bend; the plate template is flat (see the bracket template)")
    outline = _outline(graph, ("length", "width", "thickness"))
    plan = Plan(template="plate")
    for role in ("length", "width", "thickness"):
        n = outline[role]
        plan.params.append(Param(role, _mm(n), _source(n), f"plate {role}, from {n.id}"))
    children = _children(graph)
    _add_holes(plan, graph, children)
    slots = _features(graph, "slot")
    if len(slots) > 1:
        raise NoTemplateError("more than one slot; the plate template has one centred slot")
    if slots:
        kids = children.get(slots[0].id, {})
        if not {"length", "width"} <= set(kids):
            raise NoTemplateError(f"{slots[0].id}: needs length and width")
        for key in ("length", "width"):
            plan.params.append(
                Param(f"slot_{key}", _mm(kids[key]), _source(kids[key]), f"slot {key}, from {kids[key].id}")
            )
        plan.slot = ("slot_length", "slot_width")
    return plan


def render_plate(plan: Plan, header: str) -> str:
    """The CadQuery source for a ``plate`` plan. Editing a parameter line changes the model."""
    lines = [f'"""{header}"""', "import cadquery as cq", ""]
    lines.append(
        "# --- parameters (mm); each one traces to a drawing dimension (see the parameter table) ---"
    )
    for p in plan.params:
        lines.append(f"{p.name} = {p.value!r}  # {p.comment}")
    lines += [
        "",
        "# --- model: x along the length, y along the width, origin at the plan view's datum corner ---",
        "result = cq.Workplane('XY').box(length, width, thickness, centered=False)",
    ]
    for x, y, d in plan.holes:
        lines.append(
            f"result = result.cut(cq.Workplane('XY').center({x}, {y}).circle({d} / 2)"
            ".extrude(thickness + 2).translate((0, 0, -1)))"
        )
    if plan.slot:
        sl, sw = plan.slot
        lines.append(
            f"result = result.cut(cq.Workplane('XY').center(length / 2, width / 2).slot2D({sl}, {sw})"
            ".extrude(thickness + 2).translate((0, 0, -1)))"
        )
    return "\n".join(lines) + "\n"


# --- bracket -----------------------------------------------------------------------------------


def _flange_height(graph: DesignGraph, taken: set[str]) -> DesignNode:
    """The upright flange's outer height.

    Block 2 names a bracket's plan-view length and width (``role``) but not the height of the
    upright flange. It is the one part-level linear dimension left once the outline dimensions
    and the bend's thickness dimension are taken. Any other count is ambiguous and stops the
    template rather than guessing.
    """
    left = [
        n
        for n in graph.nodes
        if n.kind == "parameter"
        and n.attributes.get("association") == "part_level"
        and n.attributes.get("name") in _LINEAR
        and not n.attributes.get("role")
        and not set(n.attributes.get("dimensions") or []) & taken
    ]
    if len(left) != 1:
        raise NoTemplateError(
            "flange height: expected one part-level linear dimension besides the outline and the "
            f"bend thickness, found {len(left)} ({[n.id for n in left]})"
        )
    return left[0]


def plan_bracket(graph: DesignGraph) -> Plan:
    """Match the ``bracket`` template (sheet-metal L-bracket), or raise ``NoTemplateError``.

    Parameters and where each comes from on the drawing (block 2 design graph):

    | parameter | meaning | design-graph node |
    |---|---|---|
    | ``flange_a`` | outer height of the upright flange | the remaining part-level linear dimension |
    | ``flange_b`` | outer length of the horizontal flange | part-level dimension with ``role`` length |
    | ``width`` | width of both flanges | part-level dimension with ``role`` width |
    | ``thickness`` | sheet thickness | ``bend1.thickness`` |
    | ``bend_radius`` | inner bend radius | ``bend1.radius`` |
    | ``holeN_x/_y/_diameter`` | holes in the horizontal flange, from the outer back face | ``holeN.*`` |
    """
    bends = _features(graph, "bend")
    if len(bends) != 1:
        raise NoTemplateError(f"the bracket template has one bend; the drawing has {len(bends)}")
    if _features(graph, "slot"):
        raise NoTemplateError("the bracket template has no slots")
    bend = bends[0]
    children = _children(graph)
    kids = children.get(bend.id, {})
    if not {"radius", "thickness"} <= set(kids):
        raise NoTemplateError(f"{bend.id}: needs radius and thickness (has {sorted(kids)})")
    outline = _outline(graph, ("length", "width"))
    taken = {h for n in (*outline.values(), kids["thickness"]) for h in n.attributes.get("dimensions") or []}
    height = _flange_height(graph, taken)
    plan = Plan(template="bracket")
    for name, node, what in (
        ("flange_a", height, "outer height of the upright flange (the part-level dimension left over)"),
        ("flange_b", outline["length"], "outer length of the horizontal flange (plan-view length)"),
        ("width", outline["width"], "bracket width (plan-view width)"),
        ("thickness", kids["thickness"], "sheet thickness"),
        ("bend_radius", kids["radius"], "inner bend radius"),
    ):
        plan.params.append(Param(name, _mm(node), _source(node), f"{what}, from {node.id}"))
    _add_holes(plan, graph, children)
    t, r = plan.value("thickness"), plan.value("bend_radius")
    if t <= 0 or r <= 0:
        raise NoTemplateError(f"thickness {t:g} mm and inner bend radius {r:g} mm must both be above zero")
    for name in ("flange_a", "flange_b"):
        if plan.value(name) <= t + r:
            raise NoTemplateError(
                f"{name} {plan.value(name):g} mm does not reach past the bend ({t + r:g} mm)"
            )
    b, w = plan.value("flange_b"), plan.value("width")
    for x, y, d in plan.holes:
        hx, hy, hr = plan.value(x), plan.value(y), plan.value(d) / 2
        if hx - hr < t + r or hx + hr > b or hy - hr < 0 or hy + hr > w:
            raise NoTemplateError(
                f"{x[: -len('_x')]} is not on the flat of the horizontal flange "
                f"(x {hx:g}, y {hy:g}, diameter {2 * hr:g} mm; flat from x {t + r:g} to {b:g} mm)"
            )
    return plan


def render_bracket(plan: Plan, header: str) -> str:
    """The CadQuery source for a ``bracket`` plan. Editing a parameter line changes the model."""
    lines = [f'"""{header}"""', "import math", "", "import cadquery as cq", ""]
    lines.append(
        "# --- parameters (mm); each one traces to a drawing dimension (see the parameter table) ---"
    )
    for p in plan.params:
        lines.append(f"{p.name} = {p.value!r}  # {p.comment}")
    lines += [
        "",
        "# --- model: x along the horizontal flange from the outer back face, y along the width,",
        "#     z up the upright flange. Profile in the XZ plane, bend centre at (c, c). ---",
        "c = thickness + bend_radius  # outer bend radius; the bend centre sits c from both outer faces",
        "k = math.sqrt(0.5)  # cos 45 deg: the arcs' mid points",
        "profile = (",
        "    cq.Workplane('XZ')",
        "    .moveTo(0, flange_a)",
        "    .lineTo(0, c)",
        "    .threePointArc((c - c * k, c - c * k), (c, 0))",
        "    .lineTo(flange_b, 0)",
        "    .lineTo(flange_b, thickness)",
        "    .lineTo(c, thickness)",
        "    .threePointArc((c - bend_radius * k, c - bend_radius * k), (thickness, c))",
        "    .lineTo(thickness, flange_a)",
        "    .close()",
        ")",
        "result = profile.extrude(-width)  # the XZ plane faces -y; extrude toward +y",
    ]
    for x, y, d in plan.holes:
        lines.append(
            f"result = result.cut(cq.Workplane('XY').center({x}, {y}).circle({d} / 2)"
            ".extrude(thickness + 2).translate((0, 0, -1)))"
        )
    return "\n".join(lines) + "\n"
