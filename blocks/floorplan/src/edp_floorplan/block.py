"""Floor-plan design block ``fp_design``: a ``floor_plan_brief`` in, the laid-out plan out (OD-79).

Outputs, all in the run's Fabric folder:

- ``floor_plan``: walls, openings, rooms, slabs and levels, each with source locators;
- ``dxf``: the dimensioned plan drawing, one plan per level (``drawing.py``);
- ``plan_model``: the 3D model for the console viewer (``model3d.py``);
- ``building_graph``: the plan's components, what each is part of and how they are linked (``components.py``,
  stage D1); ``fp_read`` writes one too.

The run stops for a person's review when the brief carries assumptions the design chat made (values
the person did not give) or the layout had to change something; otherwise it completes. Settings
come from the ``residential`` domain pack, whose values are illustrative (OD-80), and the block says
so on every run.
"""

import os
import time
from pathlib import Path

from edp_contracts import Artifact, BlockRequest, BlockResult, Flag, SourceLocator
from edp_contracts.artifacts.building_graph import SCHEMA_VERSION as GRAPH_SCHEMA_VERSION
from edp_contracts.artifacts.floor_plan import SCHEMA_VERSION, FloorPlan, PlanBrief
from edp_floorplan.components import building_graph, summary
from edp_floorplan.drawing import write_dxf
from edp_floorplan.layout import LayoutError, layout
from edp_floorplan.model3d import plan_mesh
from edp_floorplan.pack import PACK, PackError, load_layout
from edp_floorplan.quantities import quantities
from edp_kit import ArtifactStore


class FloorPlanDesign:
    name = "fp_design"
    version = "0.1.0"
    accepts = {"floor_plan_brief"}
    produces = {"floor_plan", "dxf", "plan_model"}

    def __init__(self, store: ArtifactStore | None = None) -> None:
        self._store = store

    @property
    def store(self) -> ArtifactStore:
        if self._store is None:
            from edp_fabric import FabricStore  # entry-point loading: local Fabric (ADR-0008)

            data_dir = os.environ.get("EDP_DATA_DIR")
            if not data_dir:
                raise RuntimeError(
                    "FloorPlanDesign needs a store, or EDP_DATA_DIR set to the local data folder"
                )
            self._store = FabricStore(Path(data_dir) / "fabric")
        return self._store

    def run(self, req: BlockRequest) -> BlockResult:
        started = time.perf_counter()
        briefs = [a for a in req.inputs if a.kind == "floor_plan_brief"]
        if len(briefs) != 1:
            return self._failed(
                req, "BRIEF_MISSING", f"expected one floor_plan_brief input, got {len(briefs)}"
            )
        art = briefs[0]
        try:
            brief = PlanBrief.model_validate_json(self.store.read(art.uri))
        except ValueError as exc:
            return self._failed(req, "BRIEF_INVALID", f"the brief does not match the schema: {exc}")
        try:
            pack = load_layout(str(req.params.get("domain_pack") or PACK))
        except PackError as exc:
            return self._failed(req, "PACK_INVALID", str(exc))
        source = art.sources[0] if art.sources else None
        if source is None:
            return self._failed(req, "BRIEF_UNTRACED", "the brief has no source locator")
        try:
            plan, flags = layout(brief, pack, source)
        except LayoutError as exc:
            return BlockResult(
                run_id=req.run_id,
                status="failed",
                outputs=[],
                flags=[Flag(code="LAYOUT_IMPOSSIBLE", message=r, severity="block") for r in exc.reasons],
                metrics={},
            )
        plan.brief_uri = art.uri
        dxf, handles = write_dxf(plan)
        plan.drawing_handles = handles
        mesh = plan_mesh(plan)
        for i, text in enumerate(brief.assumptions):
            flags.append(
                Flag(
                    code="DESIGN_ASSUMPTION",
                    message=f"Not given by the person, assumed: {text}",
                    severity="review",
                    target=source.model_copy(update={"handle": f"assumptions[{i}]"}),
                )
            )
        if pack.illustrative:
            flags.append(
                Flag(
                    code="ILLUSTRATIVE_SETTINGS",
                    message="Wall, door, window and storey sizes come from illustrative pack settings, not a "
                    "building code (OD-80)",
                    severity="info",
                    target=pack.locator(),
                )
            )
        write = self.store.write
        plan_uri = write(req.run_id, self.name, "floor_plan.json", plan.model_dump_json().encode())
        dxf_uri = write(req.run_id, self.name, "plan.dxf", dxf)
        model_uri = write(req.run_id, self.name, "plan_model.json", mesh.model_dump_json().encode())
        sources = [source, pack.locator()]
        graph_art, graph_metrics = self._graph(req, plan, plan_uri, sources, flags)
        outputs = [
            Artifact(kind="floor_plan", uri=plan_uri, schema_version=SCHEMA_VERSION, sources=sources),
            Artifact(kind="dxf", uri=dxf_uri, schema_version="file", sources=sources),
            Artifact(kind="plan_model", uri=model_uri, schema_version="mesh", sources=sources),
            graph_art,
        ]
        stopping = [f for f in flags if f.severity != "info"]
        metrics = {
            "quantities": quantities(plan),
            "components": graph_metrics,
            "pack": {"name": pack.path.parent.name, "sha256": pack.sha256, "illustrative": pack.illustrative},
            "seconds": round(time.perf_counter() - started, 4),
        }
        return BlockResult(
            run_id=req.run_id,
            status="needs_review" if stopping else "ok",
            outputs=outputs,
            flags=flags,
            metrics=metrics,
        )

    def _graph(
        self,
        req: BlockRequest,
        plan: FloorPlan,
        plan_uri: str,
        sources: list[SourceLocator],
        flags: list[Flag],
    ) -> tuple[Artifact, dict]:
        """The plan's building graph (stage D1): written beside the plan; what did not fit is noted."""
        graph = building_graph(plan, plan_uri)
        uri = self.store.write(req.run_id, self.name, "building_graph.json", graph.model_dump_json().encode())
        if graph.issues:
            shown = "; ".join(i.message for i in graph.issues[:5])
            more = f" and {len(graph.issues) - 5} more" if len(graph.issues) > 5 else ""
            flags.append(
                Flag(
                    code="COMPONENT_GRAPH_ISSUES",
                    message=f"The component graph found {len(graph.issues)} inconsistencies in the plan: "
                    f"{shown}{more}",
                    severity="info",
                )
            )
        art = Artifact(kind="building_graph", uri=uri, schema_version=GRAPH_SCHEMA_VERSION, sources=sources)
        return art, summary(graph)

    def _failed(self, req: BlockRequest, code: str, message: str) -> BlockResult:
        return BlockResult(
            run_id=req.run_id,
            status="failed",
            outputs=[],
            flags=[Flag(code=code, message=message, severity="block")],
            metrics={},
        )


class FloorPlanRead(FloorPlanDesign):
    """``fp_read``: an uploaded floor-plan DXF in, the ``floor_plan`` read from it out (phase C; OD-82).

    Every element keeps the drawing's entity handles as source locators. The run stops for a person to
    review the reading: a plan never gives storey height, slab thickness or door and window heights, so
    those always come from the pack and are flagged."""

    name = "fp_read"
    version = "0.1.0"
    accepts = {"dxf"}
    produces = {"floor_plan", "plan_model"}

    def run(self, req: BlockRequest) -> BlockResult:
        from edp_floorplan.pack import load_json
        from edp_floorplan.read import ReadError, read_dxf

        started = time.perf_counter()
        arts = [a for a in req.inputs if a.kind == "dxf"]
        if len(arts) != 1:
            return self._failed(req, "DRAWING_MISSING", f"expected one dxf input, got {len(arts)}")
        art = arts[0]
        source = art.sources[0] if art.sources else None
        if source is None:
            return self._failed(req, "DRAWING_UNTRACED", "the drawing has no source locator")
        pack_name = str(req.params.get("domain_pack") or PACK)
        try:
            layout_pack = load_layout(pack_name)
            reading = load_json(pack_name, "reading.json")
            result = read_dxf(self.store.read(art.uri), source.file_id, source.version, reading, layout_pack)
        except PackError as exc:
            return self._failed(req, "PACK_INVALID", str(exc))
        except ReadError as exc:
            return self._failed(req, "PLAN_NOT_READ", str(exc))
        plan = result.plan
        if plan.name == "Floor plan":  # no title on the drawing: name the plan after the uploaded file
            stem = art.uri.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            plan.name = stem.replace("_", " ").replace("-", " ").strip() or plan.name
        elements: list[tuple[str, list[SourceLocator]]] = [(w.id, w.sources) for w in plan.walls]
        elements += [(o.id, o.sources) for o in plan.openings]
        elements += [(r.id, r.sources) for r in plan.rooms]
        plan.drawing_handles = {
            eid: [h for s in srcs for h in (s.handle or "").split(",") if h and s.file_id == source.file_id]
            for eid, srcs in elements
        }
        mesh = plan_mesh(plan)
        flags = list(result.flags)
        if layout_pack.illustrative:
            flags.append(
                Flag(
                    code="ILLUSTRATIVE_SETTINGS",
                    message="Heights not on the plan come from illustrative pack settings, not a "
                    "building code "
                    "(OD-80)",
                    severity="info",
                    target=layout_pack.locator(),
                )
            )
        write = self.store.write
        plan_uri = write(req.run_id, self.name, "floor_plan.json", plan.model_dump_json().encode())
        model_uri = write(req.run_id, self.name, "plan_model.json", mesh.model_dump_json().encode())
        sources = [source, reading.locator(), layout_pack.locator()]
        graph_art, graph_metrics = self._graph(req, plan, plan_uri, sources, flags)
        stopping = [f for f in flags if f.severity != "info"]
        return BlockResult(
            run_id=req.run_id,
            status="needs_review" if stopping else "ok",
            outputs=[
                Artifact(kind="floor_plan", uri=plan_uri, schema_version=SCHEMA_VERSION, sources=sources),
                Artifact(kind="plan_model", uri=model_uri, schema_version="mesh", sources=sources),
                graph_art,
            ],
            flags=flags,
            metrics={
                "read": result.stats,
                "quantities": quantities(plan),
                "components": graph_metrics,
                "reading_sha256": reading.sha256,
                "seconds": round(time.perf_counter() - started, 4),
            },
        )


def plan_of(data: bytes) -> FloorPlan:
    return FloorPlan.model_validate_json(data)
