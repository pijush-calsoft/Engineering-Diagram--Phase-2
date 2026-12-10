"""Block 6, Solver Connectors, as a plug-in (plan §3, Phase 5): ``step`` + ``design_graph`` in,
``margins`` out.

The part family comes from the part, not from the pack (``part_family``): a design graph with
a bend is a sheet-metal ``bracket``; a flat plate with a complete outline takes the pack's plate
family (``base_plate`` in the construction pack). When no load case in the pack applies to that
family, the run passes through with an ``info`` flag (ADR-0010, OD-68): the model from block 5
stands and no margin is claimed.

For each load case in the domain pack that applies to the part family:

1. Mesh the STEP model with Gmsh (second-order tetrahedra), check it for inverted elements and
   re-mesh finer when it has any (``mesh_check``; ``MESH_QUALITY`` flag), and record mesh quality.
2. Build the boundary conditions from the load case. ``base_plate_uplift``: the anchor-bolt
   bores are fixed and the column's tension is spread over the top-face nodes inside the column
   footprint, centred on the plate.
3. Run the selected solver (``params["solver"]``: ``calculix`` by default, ``code_aster``; table
   ``SOLVERS``) and read the maximum von Mises stress and displacement.
4. Margin = allowable / computed, with allowable = f_y / gamma_M0 from the material card
   (``Margin.margin``; deck slide 53: "margin is capacity over demand; 1.0 means failure").

Every margin carries the governing location on the model, the solver run id, the load-case row
(file hash and case id) and the model version (plan Phase 5 exit criterion).

Modelling limits, stated in each result: linear elastic, small displacement; bolts modelled as
fixed bores (no bolt stiffness, no washer contact, no grout); load as equal nodal forces over the
footprint. The peak stress at a fixed bore edge is mesh-sensitive.
"""

import hashlib
import importlib
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, NamedTuple

from edp_b6_solvers import calculix, fmea, mesh_check, packs
from edp_contracts import Artifact, BlockRequest, BlockResult, Flag, SourceLocator
from edp_contracts.artifacts.design_graph import DesignGraph
from edp_contracts.artifacts.margins import SCHEMA_VERSION, Margin, Margins
from edp_contracts.artifacts.solver_runs import SCHEMA_VERSION as RUNS_SCHEMA_VERSION
from edp_contracts.artifacts.solver_runs import MaterialUsed, MeshInfo, SolverRun, SolverRuns
from edp_kit import ArtifactStore, OverrideError, overrides, pass_through, skip_reason
from edp_kit.readings import live_features

ASSUMPTIONS = [
    "linear elastic, small displacement",
    "anchor bolt bores fixed (no bolt stiffness, washer contact or grout)",
    "column tension as equal nodal forces over the footprint on the top face",
    "peak stress at a fixed bore edge is mesh-sensitive",
]

DEFAULT_TIMEOUT_S = 1800.0  # deck slide 48 CalculiX adapter spec example: "timeout_s: 1800"
# The family a flat plate belongs to in each pack: the construction pack's plates are column base
# plates (OD-55). A flat plate in any other pack is the generic ``plate`` family.
FAMILY_BY_PACK = {"construction": "base_plate"}
PLATE_ROLES = ("length", "width", "thickness")


class Connector(NamedTuple):
    """One solver connector (OD-3 "all solver"; plan §4.2 block 6), by module and function names.

    Every connector module in ``edp_b6_solvers`` has the call style of the CalculiX connector:

    - ``write(mesh, E, nu, fixed, loads) -> job``: the solver's input for block 6's linear static
      problem (units mm, N, MPa; ``fixed`` node ids clamped in x, y, z; ``loads`` node id -> (fx, fy, fz));
    - ``run(job, mesh, timeout) -> calculix.Results``: solve it in a separate process, raise
      ``calculix.SolverUnavailableError`` when the tool is not installed and ``RuntimeError`` when it fails.

    The functions are looked up when a run starts, so a module is imported only when it is selected.
    """

    module: str
    write: str
    run: str
    run_prefix: str  # solver run ids: "<prefix>-<10 hex>"


# Solver selection, ``params["solver"]`` (default ``DEFAULT_SOLVER``). Add a connector with one line.
SOLVERS: dict[str, Connector] = {
    "calculix": Connector("calculix", "write_inp", "run_ccx", "ccx"),
    "code_aster": Connector("code_aster", "write_study", "run_code_aster", "aster"),
    "fenicsx": Connector("fenicsx", "write_job", "run_fenicsx", "fx"),
}
DEFAULT_SOLVER = "calculix"  # plan Phase 5 task 3: CalculiX is the default structural solver


def solve(
    solver: str,
    mesh: calculix.Mesh,
    E: float,
    nu: float,
    fixed: list[int],
    loads: dict[int, tuple[float, float, float]],
    timeout: float,
) -> calculix.Results:
    """Write and run block 6's linear static problem with the named connector (``SOLVERS``)."""
    conn = SOLVERS[solver]
    module = importlib.import_module(f"edp_b6_solvers.{conn.module}")
    job = getattr(module, conn.write)(mesh, E, nu, fixed, loads)
    result: calculix.Results = getattr(module, conn.run)(job, mesh, timeout)
    return result


def timeout_s() -> float:
    value = os.environ.get("EDP_SOLVER_TIMEOUT_S", "").strip()
    return float(value) if value else DEFAULT_TIMEOUT_S


def _outline(graph: DesignGraph) -> dict[str, float]:
    out: dict[str, float] = {}
    for n in graph.nodes:
        role = n.attributes.get("role")
        if n.kind == "parameter" and role and n.attributes.get("value_mm") is not None:
            out.setdefault(str(role), float(n.attributes["value_mm"]))
    return out


def part_family(graph: DesignGraph, pack_name: str) -> str | None:
    """The part's family from its design graph (the same shape test block 4 uses to pick a template).

    A bend makes a sheet-metal ``bracket``; no bend and a complete plate outline (block 2 roles
    length, width, thickness) make a flat plate, whose family the pack names (``FAMILY_BY_PACK``).
    None when the graph shows neither.
    """
    if any(n.feature_type == "bend" for n in live_features(graph)):
        return "bracket"
    roles = {n.attributes.get("role") for n in graph.nodes if n.kind == "parameter"}
    if set(PLATE_ROLES) <= roles:
        return FAMILY_BY_PACK.get(pack_name, "plate")
    return None


def _hole_diameters(graph: DesignGraph) -> list[float]:
    return [
        float(n.attributes["value_mm"])
        for n in graph.nodes
        if n.kind == "parameter"
        and n.id.startswith("hole")
        and n.id.endswith(".diameter")
        and n.attributes.get("value_mm") is not None
    ]


def _mesh_assumptions(checked: mesh_check.MeshCheck, flag: Flag | None) -> list[str]:
    """What the mesh check did, stated on each solver run (empty when the first mesh was valid)."""
    if flag is None:
        return []
    if flag.severity == "info":
        return [
            f"the mesh with block 6's element sizes had inverted elements; re-meshed with {checked.factor:g} "
            "times the sizes (mesh check, OD-57)"
        ]
    return [
        "every re-mesh had inverted elements; solved on the mesh with block 6's own sizes, which has "
        "inverted elements (mesh check, OD-57)"
    ]


def mesh_sizes(thickness: float, holes: list[float]) -> tuple[float, float]:
    """Element size: half the smaller of the thickness and the smallest hole; a quarter of that at
    the finest. Starting values, not plan values (OD-57); a convergence check is still open."""
    base = min([thickness, *holes]) / 2
    return base, base / 4


class SolverConnectors:
    name = "b6_solvers"
    version = "0.1.0"
    accepts = {"step", "design_graph"}
    produces = {"margins", "solver_runs"}

    def __init__(self, store: ArtifactStore | None = None) -> None:
        self._store = store

    @property
    def store(self) -> ArtifactStore:
        if self._store is None:
            from edp_fabric import FabricStore  # entry-point loading: local Fabric (ADR-0008)

            data_dir = os.environ.get("EDP_DATA_DIR")
            if not data_dir:
                raise RuntimeError(
                    "SolverConnectors needs a store, or EDP_DATA_DIR set to the local data folder"
                )
            self._store = FabricStore(Path(data_dir) / "fabric")
        return self._store

    def run(self, req: BlockRequest) -> BlockResult:
        reason = skip_reason(req)
        if reason:
            return pass_through(self.name, self.produces, req, reason)
        solver = str(req.params.get("solver") or DEFAULT_SOLVER)
        if solver not in SOLVERS:
            return self._fail(req, "UNKNOWN_SOLVER", f"solver {solver!r} is not one of {sorted(SOLVERS)}")
        pack_name = str(req.params["domain_pack"])
        steps = [a for a in req.inputs if a.kind == "step"]
        graphs = [a for a in req.inputs if a.kind == "design_graph"]
        if not steps or not graphs:
            return self._fail(req, "MISSING_INPUT", "block 6 needs a STEP model and its design graph")
        try:
            materials = packs.load(pack_name, "materials.json")
            cases = packs.load(pack_name, "load_cases.json")
        except packs.PackError as exc:
            return self._fail(req, "DOMAIN_PACK_MISSING", str(exc))
        # The pack's FMEA sheet (OD-76) is read before meshing: a bad sheet fails the run before
        # any solver time is spent or any output is written.
        try:
            sheet = fmea.load_pack(pack_name)
        except fmea.FmeaError as exc:
            return self._fail(req, "FMEA_INVALID", str(exc))
        graph = DesignGraph.model_validate_json(self.store.read(graphs[0].uri))
        outline = _outline(graph)
        try:
            # The STEP was built with the run's overrides (block 4); size the mesh, choose the
            # yield band and place the loads with the same values.
            outline.update(overrides(req))
        except OverrideError as exc:
            return self._fail(req, "BAD_OVERRIDE", str(exc))

        family = part_family(graph, pack_name)
        if family is None:
            why = "design graph shows no known part family (no bend, no complete plate outline)"
            return self._fail(req, "MISSING_INPUT", why)
        applicable = [lc for lc in cases.data["load_cases"] if family in lc.get("applies_to", [])]
        if not applicable:
            # Nothing to solve for this family in this pack (ADR-0010, OD-68): pass the run through
            # so it completes with its model, rather than fail or borrow another family's case.
            return pass_through(
                self.name, self.produces, req, f"no load case in pack {pack_name!r} applies to {family}"
            )
        wanted = req.params.get("load_cases")
        selected = [lc for lc in applicable if not wanted or lc["id"] in wanted]
        if not selected:
            return self._fail(req, "NO_LOAD_CASE", f"no load case in pack {pack_name!r} applies to {family}")

        grade = next((str(n.attributes.get("name")) for n in graph.nodes if n.kind == "material"), None)
        if grade is None or "thickness" not in outline:
            return self._fail(req, "MISSING_INPUT", "design graph needs a material and the plate thickness")
        try:
            card = packs.material(materials, grade, outline["thickness"])
        except packs.PackError as exc:
            return self._fail(req, "MATERIAL_UNKNOWN", str(exc))

        step_art = steps[0]
        step_bytes = self.store.read(step_art.uri)
        model_version = f"{step_art.uri}#sha256={hashlib.sha256(step_bytes).hexdigest()[:16]}"
        flags: list[Flag] = []
        margins: list[Margin] = []
        runs: list[SolverRun] = []
        size_max, size_min = mesh_sizes(outline["thickness"], _hole_diameters(graph))
        with tempfile.TemporaryDirectory(prefix="edp-b6-") as tmp:
            step_file = Path(tmp) / "model.step"
            step_file.write_bytes(step_bytes)
            started = time.perf_counter()
            try:
                checked, mesh_flag = self._mesh(step_file, size_max, size_min)
            except calculix.SolverUnavailableError as exc:
                return self._fail(req, exc.code, str(exc))
            mesh_seconds = time.perf_counter() - started
            mesh = checked.mesh
            if mesh_flag is not None:
                flags.append(mesh_flag)
            assumptions = [*ASSUMPTIONS, *_mesh_assumptions(checked, mesh_flag)]
            for lc in selected:
                if lc.get("illustrative"):
                    flags.append(
                        Flag(
                            code="ILLUSTRATIVE_LOAD",
                            message=f"{lc['id']} is an illustrative load, not a design value (OD-56)",
                            target=cases.locator(lc["id"]),
                            severity="info",
                        )
                    )
                if lc["kind"] != "base_plate_uplift":
                    flags.append(Flag(code="LOAD_CASE_UNSUPPORTED", message=f"{lc['id']}: kind {lc['kind']}"))
                    continue
                fixed, loads, loaded = self._uplift(mesh, outline, lc)
                if not fixed or not loaded:
                    flags.append(
                        Flag(
                            code="BOUNDARY_CONDITIONS",
                            message=f"{lc['id']}: no bore or footprint nodes found",
                        )
                    )
                    continue
                run_id = f"{SOLVERS[solver].run_prefix}-{uuid.uuid4().hex[:10]}"
                t0 = time.perf_counter()
                try:
                    result = solve(solver, mesh, card.E, card.nu, fixed, loads, timeout_s())
                except calculix.SolverUnavailableError as exc:
                    return self._fail(req, exc.code, str(exc))
                allowable = card.fy / card.gamma_M0
                where = SourceLocator(
                    file_id=hashlib.sha256(step_bytes).hexdigest(),
                    version=model_version,
                    handle=f"element {result.max_element}",
                    bbox=(result.max_point[0], result.max_point[1], result.max_point[0], result.max_point[1]),
                    confidence=1.0,
                )
                margins.append(
                    Margin(
                        load_case_id=lc["id"],
                        quantity="stress",
                        allowable=allowable,
                        computed=result.max_von_mises,
                        governing_location=where,
                        solver_run_id=run_id,
                        load_case_row=cases.locator(lc["id"]),
                        model_version=model_version,
                    )
                )
                runs.append(
                    SolverRun(
                        solver_run_id=run_id,
                        solver=solver,
                        solver_version=result.extra.get("version"),
                        load_case_id=lc["id"],
                        load_case_row=cases.locator(lc["id"]),
                        illustrative_load=bool(lc.get("illustrative")),
                        model_version=model_version,
                        material=MaterialUsed(
                            grade=card.grade,
                            fy_MPa=card.fy,
                            gamma_M0=card.gamma_M0,
                            E_MPa=card.E,
                            nu=card.nu,
                            row=card.row,
                        ),
                        total_force_N=float(lc["axial_tension_kN"]) * 1000.0,
                        fixed_nodes=len(fixed),
                        loaded_nodes=loaded,
                        max_von_mises_MPa=result.max_von_mises,
                        max_point_mm=result.max_point,
                        max_displacement_mm=result.max_displacement,
                        allowable_MPa=allowable,
                        seconds=round(time.perf_counter() - t0, 2),
                        assumptions=assumptions,
                    )
                )
        doc = Margins(margins=margins)
        uri = self.store.write(req.run_id, self.name, "margins.json", doc.model_dump_json().encode())
        run_record = SolverRuns(
            domain_pack=pack_name,
            materials_sha256=materials.sha256,
            load_cases_sha256=cases.sha256,
            mesh=MeshInfo(
                elements=int(mesh.quality["elements"]),
                nodes=len(mesh.nodes),
                element_type="C3D10",
                size_max_mm=size_max * checked.factor,
                size_min_mm=size_min * checked.factor,
                min_scaled_jacobian=mesh.quality.get("min_scaled_jacobian"),
                mean_scaled_jacobian=mesh.quality.get("mean_scaled_jacobian"),
            ),
            runs=runs,
        )
        runs_uri = self.store.write(
            req.run_id, self.name, "solver_runs.json", run_record.model_dump_json().encode()
        )
        for m in margins:
            if m.margin < 1.0:
                flags.append(
                    Flag(
                        code="MARGIN_BELOW_ONE",
                        message=f"{m.load_case_id}: margin {m.margin:.2f} < 1.0",
                        target=m.governing_location,
                    )
                )
        # FMEA sheet of the pack (OD-76): every failure mode is matched to a margin by load case
        # and quantity; a mode with no margin is listed as not checked.
        fmea_summary = None
        if sheet is not None:
            checks = fmea.coverage(sheet, margins, [lc["id"] for lc in cases.data["load_cases"]])
            flags.extend(fmea.coverage_flags(checks))
            if sheet.illustrative:
                flags.append(
                    Flag(
                        code="ILLUSTRATIVE_FMEA",
                        message="the FMEA sheet is illustrative (OD-76)",
                        severity="info",
                    )
                )
            fmea_summary = fmea.summary(checks)
        metrics: dict[str, Any] = {
            "solver": solver,
            "fmea": fmea_summary,
            "thickness_mm": outline["thickness"],
            "overrides": overrides(req),
            "mesh_seconds": round(mesh_seconds, 2),
            "mesh_check": checked.summary(),
            "runs": [
                {
                    "load_case": r.load_case_id,
                    "seconds": r.seconds,
                    "margin": r.allowable_MPa / r.max_von_mises_MPa,
                }
                for r in runs
            ],
        }
        sources = [*step_art.sources]
        status = "needs_review" if any(f.severity in ("review", "block") for f in flags) else "ok"
        outputs: list[Artifact] = []
        if margins:
            outputs = [
                Artifact(kind="margins", uri=uri, schema_version=SCHEMA_VERSION, sources=sources),
                Artifact(
                    kind="solver_runs", uri=runs_uri, schema_version=RUNS_SCHEMA_VERSION, sources=sources
                ),
            ]
        else:
            status = "failed"
        return BlockResult(run_id=req.run_id, status=status, outputs=outputs, flags=flags, metrics=metrics)

    @staticmethod
    def _mesh(step_file: Path, size_max: float, size_min: float) -> tuple[mesh_check.MeshCheck, Flag | None]:
        """Mesh with the quality check (``mesh_check``): re-mesh while elements are inverted.

        ``MESH_QUALITY`` is ``info`` when a re-mesh gave a valid mesh and ``review`` when none did; the
        run then solves on the mesh with block 6's own sizes and says so."""

        def mesher(a: float, b: float) -> calculix.Mesh:
            return calculix.mesh_step(
                step_file, a, b, timeout_s(), high_order_optimize=mesh_check.HIGH_ORDER_OPTIMIZE
            )

        try:
            checked = mesh_check.check(mesher, size_max, size_min)
        except mesh_check.InvalidMeshError as exc:
            checked = mesh_check.MeshCheck(exc.first, 1.0, exc.attempts)
            return checked, Flag(
                code="MESH_QUALITY",
                message=f"{exc}; solved on the mesh with block 6's own sizes, results may be wrong",
                severity="review",
            )
        if not checked.remeshed:
            return checked, None
        first = checked.attempts[0]["min_scaled_jacobian"]
        return checked, Flag(
            code="MESH_QUALITY",
            message=f"inverted elements (min scaled Jacobian {first:.3g}) at block 6's element sizes; "
            f"re-meshed with {checked.factor:g} times the sizes (min scaled Jacobian "
            f"{checked.attempts[-1]['min_scaled_jacobian']:.3g})",
            severity="info",
        )

    @staticmethod
    def _uplift(
        mesh: calculix.Mesh, outline: dict[str, float], lc: dict[str, Any]
    ) -> tuple[list[int], dict[int, tuple[float, float, float]], int]:
        fixed = sorted(mesh.sets.get("bores", []))
        bx, by = (float(v) for v in lc["column_footprint_mm"])
        cx, cy = outline.get("length", 0.0) / 2, outline.get("width", 0.0) / 2
        top = [
            n
            for n in mesh.sets.get("top", [])
            if abs(mesh.nodes[n][0] - cx) <= bx / 2 and abs(mesh.nodes[n][1] - cy) <= by / 2
        ]
        total = float(lc["axial_tension_kN"]) * 1000.0
        loads = {n: (0.0, 0.0, total / len(top)) for n in top} if top else {}
        return fixed, loads, len(top)

    def _fail(self, req: BlockRequest, code: str, message: str) -> BlockResult:
        return BlockResult(
            run_id=req.run_id,
            status="failed",
            outputs=[],
            flags=[Flag(code=code, message=message, severity="block")],
        )
