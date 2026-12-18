"""Floor-plan design block ``fp_design``: a ``floor_plan_brief`` in, the laid-out plan out (OD-79).

Outputs, all in the run's Fabric folder:

- ``floor_plan``: walls, openings, rooms, slabs and levels, each with source locators;
- ``dxf``: the dimensioned plan drawing, one plan per level (``drawing.py``);
- ``plan_model``: the 3D model for the console viewer (``model3d.py``);
- ``building_graph``: the plan's components, what each is part of and how they are linked (``components.py``,
  stage D1);
- ``building_flows``: the load path down to inferred foundations, walking routes from the entrance and what
  depends on what (``flows.py``, stage D2);
- ``build_sequence``: the order the plan is built in, with a rough schedule, and its design phases
  (``sequence.py``, stage D3).
- ``design_intent``: why the plan is as it is, kept as checks (``intent.py``, stage D4). A run started from
  an earlier one (a design-chat change, ``params["previous_intent"]``) checks the earlier run's intents on
  the new plan; any it breaks stop the run for a person to look at (``INTENT_BROKEN``).

- ``domain_knowledge``: the pack's rule base applied to the plan, and what in the pack does not fit
  (``knowledge.py``, stage D5). Relations between the pack's files that do not hold stop the run
  (``PACK_INCONSISTENT``).

``fp_read`` writes the last five too.

The run stops for a person's review when the brief carries assumptions the design chat made (values
the person did not give) or the layout had to change something; otherwise it completes. Settings
come from the ``residential`` domain pack, whose values are illustrative (OD-80), and the block says
so on every run.
"""

import os
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from edp_contracts import Artifact, BlockRequest, BlockResult, Flag, SourceLocator
from edp_contracts.artifacts.build_sequence import SCHEMA_VERSION as SEQUENCE_SCHEMA_VERSION
from edp_contracts.artifacts.building_flows import SCHEMA_VERSION as FLOWS_SCHEMA_VERSION
from edp_contracts.artifacts.building_flows import BuildingFlows
from edp_contracts.artifacts.building_graph import SCHEMA_VERSION as GRAPH_SCHEMA_VERSION
from edp_contracts.artifacts.building_graph import BuildingGraph
from edp_contracts.artifacts.design_intent import SCHEMA_VERSION as INTENT_SCHEMA_VERSION
from edp_contracts.artifacts.design_intent import DesignIntent
from edp_contracts.artifacts.domain_knowledge import SCHEMA_VERSION as KNOWLEDGE_SCHEMA_VERSION
from edp_contracts.artifacts.domain_knowledge import DomainKnowledge
from edp_contracts.artifacts.floor_plan import SCHEMA_VERSION, FloorPlan, PlanBrief
from edp_floorplan.components import building_graph, summary
from edp_floorplan.drawing import write_dxf
from edp_floorplan.flows import building_flows
from edp_floorplan.flows import summary as flows_summary
from edp_floorplan.intent import design_intent
from edp_floorplan.intent import summary as intent_summary
from edp_floorplan.knowledge import domain_knowledge, load_pack
from edp_floorplan.knowledge import summary as knowledge_summary
from edp_floorplan.layout import LayoutError, layout
from edp_floorplan.model3d import plan_mesh
from edp_floorplan.pack import PACK, PackError, PackJson, load_json, load_layout
from edp_floorplan.quantities import quantities
from edp_floorplan.sequence import build_sequence
from edp_floorplan.sequence import summary as sequence_summary
from edp_kit import ArtifactStore


class FloorPlanDesign:
    name = "fp_design"
    version = "0.1.0"
    accepts = {"floor_plan_brief"}
    produces = {
        "floor_plan",
        "dxf",
        "plan_model",
        "building_graph",
        "building_flows",
        "build_sequence",
        "design_intent",
        "domain_knowledge",
    }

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
        graph_arts, graph_metrics = self._graph(
            req, plan, plan_uri, sources, flags, brief, source, pack["target_area_tolerance"]
        )
        outputs = [
            Artifact(kind="floor_plan", uri=plan_uri, schema_version=SCHEMA_VERSION, sources=sources),
            Artifact(kind="dxf", uri=dxf_uri, schema_version="file", sources=sources),
            Artifact(kind="plan_model", uri=model_uri, schema_version="mesh", sources=sources),
            *graph_arts,
        ]
        stopping = [f for f in flags if f.severity != "info"]
        metrics = {
            "quantities": quantities(plan),
            **graph_metrics,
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
        brief: PlanBrief | None = None,
        brief_source: SourceLocator | None = None,
        tolerance: float = 0.1,
    ) -> tuple[list[Artifact], dict]:
        """The plan's building graph (stage D1), its flows (stage D2), its build order (stage D3) and its
        design intent (stage D4).

        Only a change that breaks an earlier run's intent stops the run: what did not fit, and what the
        load path and routes found, are noted as info flags (stage D6 decides which should stop a run).
        Without the pack's ``structure.json`` or ``flows.json`` the flows and the build order are left
        out, without ``sequence.json`` the build order, and the run says so."""
        graph = building_graph(plan, plan_uri)
        write = self.store.write
        uri = write(req.run_id, self.name, "building_graph.json", graph.model_dump_json().encode())
        if graph.issues:
            flags.append(
                Flag(
                    code="COMPONENT_GRAPH_ISSUES",
                    message=f"The component graph found {len(graph.issues)} inconsistencies in the plan: "
                    + _some(i.message for i in graph.issues),
                    severity="info",
                )
            )
        arts = [
            Artifact(kind="building_graph", uri=uri, schema_version=GRAPH_SCHEMA_VERSION, sources=sources)
        ]
        metrics: dict = {"components": summary(graph)}
        pack_name = str(req.params.get("domain_pack") or PACK)
        flows: BuildingFlows | None = None
        try:
            structure, flows_pack = load_json(pack_name, "structure.json"), load_json(pack_name, "flows.json")
            flows = building_flows(plan, graph, structure, flows_pack, plan_uri, uri)
        except PackError as exc:
            flags.append(
                Flag(code="FLOWS_SKIPPED", message=f"The load path and routes were not worked out: {exc}",
                     severity="info")
            )  # fmt: skip
        if flows is not None:
            self._flows(req, plan, plan_uri, graph, uri, flows, flows_pack, sources, flags, arts, metrics)
        knowledge = self._knowledge(req, plan, plan_uri, sources, flags, arts, metrics)
        self._intent(req, plan, plan_uri, graph, flows, sources, flags, arts, metrics, brief, brief_source,
                     tolerance, knowledge)  # fmt: skip
        return arts, metrics

    def _flows(
        self,
        req: BlockRequest,
        plan: FloorPlan,
        plan_uri: str,
        graph: BuildingGraph,
        uri: str,
        flows: BuildingFlows,
        flows_pack: PackJson,
        sources: list[SourceLocator],
        flags: list[Flag],
        arts: list[Artifact],
        metrics: dict,
    ) -> None:
        write = self.store.write
        pack_name = str(req.params.get("domain_pack") or PACK)
        furi = write(req.run_id, self.name, "building_flows.json", flows.model_dump_json().encode())
        arts.append(
            Artifact(kind="building_flows", uri=furi, schema_version=FLOWS_SCHEMA_VERSION,
                     sources=[*sources, *flows.sources])
        )  # fmt: skip
        metrics["flows"] = flows_summary(flows)
        if flows.issues:
            flags.append(
                Flag(
                    code="FLOW_NOTES",
                    message=f"The load path and routes noted {len(flows.issues)} things to look at: "
                    + _some(i.message for i in flows.issues),
                    severity="info",
                    target=flows_pack.locator(),
                )
            )
        try:
            seq = build_sequence(
                plan, graph, flows, load_json(pack_name, "sequence.json"), plan_uri, uri, furi
            )
        except PackError as exc:
            flags.append(Flag(code="SEQUENCE_SKIPPED", message=f"The build order was not worked out: {exc}",
                              severity="info"))  # fmt: skip
            return
        suri = write(req.run_id, self.name, "build_sequence.json", seq.model_dump_json().encode())
        arts.append(
            Artifact(kind="build_sequence", uri=suri, schema_version=SEQUENCE_SCHEMA_VERSION,
                     sources=[*sources, *seq.sources])
        )  # fmt: skip
        metrics["sequence"] = sequence_summary(seq)
        if seq.issues:
            flags.append(
                Flag(
                    code="SEQUENCE_NOTES",
                    message=f"The build order noted {len(seq.issues)} things to look at: "
                    + _some(i.message for i in seq.issues),
                    severity="info",
                )
            )

    def _knowledge(
        self,
        req: BlockRequest,
        plan: FloorPlan,
        plan_uri: str,
        sources: list[SourceLocator],
        flags: list[Flag],
        arts: list[Artifact],
        metrics: dict,
    ) -> DomainKnowledge | None:
        """The pack's rule base applied to the plan (stage D5). Relations between the pack's files that do
        not hold stop the run: the layout would draw what the rules then fail."""
        pack_name = str(req.params.get("domain_pack") or PACK)
        try:
            dk = domain_knowledge(load_pack(pack_name), plan, plan_uri)
        except PackError as exc:
            flags.append(
                Flag(code="KNOWLEDGE_SKIPPED", severity="info",
                     message=f"The pack's rule base was not read, so rules carry no reasons: {exc}")
            )  # fmt: skip
            return None
        kuri = self.store.write(req.run_id, self.name, "domain_knowledge.json", dk.model_dump_json().encode())
        arts.append(
            Artifact(kind="domain_knowledge", uri=kuri, schema_version=KNOWLEDGE_SCHEMA_VERSION,
                     sources=[*sources, *dk.sources])
        )  # fmt: skip
        metrics["knowledge"] = knowledge_summary(dk)
        broken = [i for i in dk.issues if i.code == "RELATION_BROKEN"]
        if broken:
            flags.append(
                Flag(
                    code="PACK_INCONSISTENT",
                    message=f"{len(broken)} of the pack's relations between its files do not hold: "
                    + _some(i.message for i in broken),
                    severity="review",
                    target=dk.sources[0] if dk.sources else None,
                )
            )
        notes = [i for i in dk.issues if i.code != "RELATION_BROKEN"]
        if notes:
            flags.append(
                Flag(
                    code="KNOWLEDGE_NOTES",
                    message=f"The pack's rule base noted {len(notes)} things to look at: "
                    + _some(i.message for i in notes),
                    severity="info",
                    target=dk.sources[0] if dk.sources else None,
                )
            )
        return dk

    def _intent(
        self,
        req: BlockRequest,
        plan: FloorPlan,
        plan_uri: str,
        graph: BuildingGraph,
        flows: BuildingFlows | None,
        sources: list[SourceLocator],
        flags: list[Flag],
        arts: list[Artifact],
        metrics: dict,
        brief: PlanBrief | None,
        brief_source: SourceLocator | None,
        tolerance: float,
        knowledge: DomainKnowledge | None = None,
    ) -> None:
        pack_name = str(req.params.get("domain_pack") or PACK)
        try:
            rules: PackJson | None = load_json(pack_name, "rules.json")
        except PackError:
            rules = None
        previous: DesignIntent | None = None
        previous_uri = req.params.get("previous_intent")
        if previous_uri:
            try:
                previous = DesignIntent.model_validate_json(self.store.read(str(previous_uri)))
            except (KeyError, OSError, ValueError) as exc:
                flags.append(
                    Flag(code="PREVIOUS_INTENT_UNREAD", severity="info",
                         message=f"The earlier plan's design intent could not be read, so the change was not "
                         f"checked against it: {exc}")
                )  # fmt: skip
                previous_uri = None
        di = design_intent(
            plan, graph, flows, rules, brief, brief_source, tolerance, previous, plan_uri,
            str(previous_uri) if previous_uri else None, knowledge,
        )  # fmt: skip
        iuri = self.store.write(req.run_id, self.name, "design_intent.json", di.model_dump_json().encode())
        arts.append(
            Artifact(kind="design_intent", uri=iuri, schema_version=INTENT_SCHEMA_VERSION,
                     sources=[*sources, *di.sources])
        )  # fmt: skip
        metrics["intent"] = intent_summary(di)
        broken = [c for c in di.changes if c.verdict == "broken"]
        if broken:
            flags.append(
                Flag(
                    code="INTENT_BROKEN",
                    message=f"The change breaks {len(broken)} of the earlier plan's intents: "
                    + _some(f"{c.statement} (was {c.before}, now {c.after})" for c in broken),
                    severity="review",
                )
            )
        unmet = [i for i in di.intents if i.status == "broken"]
        if unmet:
            flags.append(
                Flag(
                    code="INTENTS_NOT_MET",
                    message=f"{len(unmet)} of the plan's {len(di.intents)} intents do not hold: "
                    + _some(f"{i.statement} ({i.measured})" for i in unmet),
                    severity="info",
                )
            )

    def _failed(self, req: BlockRequest, code: str, message: str) -> BlockResult:
        return BlockResult(
            run_id=req.run_id,
            status="failed",
            outputs=[],
            flags=[Flag(code=code, message=message, severity="block")],
            metrics={},
        )


class FloorPlanRead(FloorPlanDesign):
    """``fp_read``: an uploaded floor-plan DXF in, the ``floor_plan`` read from it out (phase C; OD-82). Also
    (stage D9, OD-92) a Pascal Editor scene saved from the console's 3D editor, read against the plan it was
    made from (``params["base_plan"]``), and an IFC file, turned into a scene by Pascal's converter.

    Every element keeps the drawing's entity handles as source locators. The run stops for a person to
    review the reading: a plan never gives storey height, slab thickness or door and window heights, so
    those always come from the pack and are flagged."""

    name = "fp_read"
    version = "0.1.0"
    accepts = {"dxf", "pascal_scene", "ifc"}
    produces = {
        "floor_plan",
        "plan_model",
        "building_graph",
        "building_flows",
        "build_sequence",
        "design_intent",
        "domain_knowledge",
    }

    def run(self, req: BlockRequest) -> BlockResult:
        from edp_floorplan.read import ReadError, read_dxf

        started = time.perf_counter()
        arts = [a for a in req.inputs if a.kind in self.accepts]
        if len(arts) != 1:
            return self._failed(
                req, "DRAWING_MISSING", f"expected one dxf, scene or IFC input, got {len(arts)}"
            )
        art = arts[0]
        source = art.sources[0] if art.sources else None
        if source is None:
            return self._failed(req, "DRAWING_UNTRACED", "the drawing has no source locator")
        pack_name = str(req.params.get("domain_pack") or PACK)
        try:
            layout_pack = load_layout(pack_name)
            reading = load_json(pack_name, "reading.json")
            if art.kind == "dxf":
                result = read_dxf(
                    self.store.read(art.uri), source.file_id, source.version, reading, layout_pack
                )
            else:
                result = self._read_scene(req, art, source, reading)
        except PackError as exc:
            return self._failed(req, "PACK_INVALID", str(exc))
        except ReadError as exc:
            return self._failed(req, "PLAN_NOT_READ", str(exc))
        plan = result.plan
        if plan.name == "Floor plan":  # no title on the drawing: name the plan after the uploaded file
            stem = art.uri.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            plan.name = stem.replace("_", " ").replace("-", " ").strip() or plan.name
        elements: list[tuple[str, list[SourceLocator]]] = [(w.id, w.sources) for w in plan.walls]
        if art.kind != "dxf":
            elements = []  # a scene's elements cite its nodes, not drawing entities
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
        graph_arts, graph_metrics = self._graph(
            req, plan, plan_uri, sources, flags, tolerance=layout_pack["target_area_tolerance"]
        )
        stopping = [f for f in flags if f.severity != "info"]
        return BlockResult(
            run_id=req.run_id,
            status="needs_review" if stopping else "ok",
            outputs=[
                Artifact(kind="floor_plan", uri=plan_uri, schema_version=SCHEMA_VERSION, sources=sources),
                Artifact(kind="plan_model", uri=model_uri, schema_version="mesh", sources=sources),
                *graph_arts,
            ],
            flags=flags,
            metrics={
                "read": result.stats,
                "quantities": quantities(plan),
                **graph_metrics,
                "reading_sha256": reading.sha256,
                "seconds": round(time.perf_counter() - started, 4),
            },
        )

    def _read_scene(self, req: BlockRequest, art: Artifact, source: SourceLocator, reading: Any) -> Any:
        """A Pascal scene (or an IFC file, through Pascal's converter) read into a plan; ``ReadError`` when it
        cannot be."""
        import base64
        import json as _json
        from types import SimpleNamespace

        from edp_floorplan import pascal
        from edp_floorplan.read import ReadError
        from edp_floorplan.scene_read import SceneError, read_scene

        data = self.store.read(art.uri)
        extra: list[Flag] = []
        if art.kind == "ifc":
            try:
                got = pascal.shared().call("ifc_import", data_b64=base64.b64encode(data).decode())
            except pascal.PascalUnavailable as exc:
                raise ReadError(
                    f"IFC files are read by Pascal's converter, which is not built: {exc}"
                ) from exc
            except RuntimeError as exc:
                raise ReadError(f"Pascal's converter could not read the IFC file: {exc}") from exc
            scene = got["scene"]
            skipped = (got.get("report") or {}).get("skippedGeometry") or {}
            if skipped.get("elements"):
                extra.append(Flag(code="IFC_GEOMETRY_SKIPPED", severity="review",
                                  message=f"Pascal's converter skipped the geometry of {skipped['elements']} "
                                  "element(s) of the IFC file"))  # fmt: skip
        else:
            try:
                scene = _json.loads(data)
            except ValueError as exc:
                raise ReadError(f"the scene is not JSON: {exc}") from exc
        base = None
        if req.params.get("base_plan"):
            base = FloorPlan.model_validate_json(self.store.read(str(req.params["base_plan"])))
        try:
            got_plan = read_scene(scene, base=base, version=source.version, reading=reading)
        except SceneError as exc:
            raise ReadError(str(exc)) from exc
        flags = [*got_plan.flags, *extra]
        what = "IFC file" if art.kind == "ifc" else "3D model"
        said = []
        if got_plan.added:
            said.append(f"added {', '.join(got_plan.added[:8])}")
        if got_plan.removed:
            said.append(f"removed {', '.join(got_plan.removed[:8])}")
        message = f"Read from a {what}" + (f": {'; '.join(said)}" if said else "")
        flags.append(Flag(code="READ_FROM_SCENE", severity="info", message=message))
        stats = {
            "walls": len(got_plan.plan.walls),
            "openings": len(got_plan.plan.openings),
            "rooms": len(got_plan.plan.rooms),
            "levels": len(got_plan.plan.levels),
            "added": got_plan.added,
            "removed": got_plan.removed,
            "source": art.kind,
        }
        return SimpleNamespace(plan=got_plan.plan, flags=flags, stats=stats)


def _some(messages: Iterable[str], shown: int = 5) -> str:
    items = list(messages)
    more = f" and {len(items) - shown} more" if len(items) > shown else ""
    return "; ".join(items[:shown]) + more


def plan_of(data: bytes) -> FloorPlan:
    return FloorPlan.model_validate_json(data)
