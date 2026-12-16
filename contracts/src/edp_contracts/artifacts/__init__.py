"""Artifact schemas v0.1 named in plan Phase 0, task 4, plus ``solver_runs`` (added 2026-11-26) and
``envelope`` (added 2026-11-27), ``floor_plan_brief`` and ``floor_plan`` (added 2026-12-02, OD-79),
``building_graph`` (added 2026-12-14, OD-84), ``building_flows`` (added 2026-12-14, OD-85),
``build_sequence`` (added 2026-12-14, OD-86), ``design_intent`` (added 2026-12-14, OD-87),
``domain_knowledge`` (added 2026-12-15, OD-88), ``verification`` (added 2026-12-16, OD-89),
``design_proposals`` (added 2026-12-16, OD-90); ``spatial_model`` (added 2026-12-16, OD-91)."""

from pydantic import BaseModel

from edp_contracts.artifacts.build_sequence import BuildSequence
from edp_contracts.artifacts.building_flows import BuildingFlows
from edp_contracts.artifacts.building_graph import BuildingGraph
from edp_contracts.artifacts.cad_script import CadScript
from edp_contracts.artifacts.design_graph import DesignGraph
from edp_contracts.artifacts.design_intent import DesignIntent
from edp_contracts.artifacts.design_proposals import DesignProposals
from edp_contracts.artifacts.domain_knowledge import DomainKnowledge
from edp_contracts.artifacts.envelope import Envelopes
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief, PlanChecks, SlabChecks
from edp_contracts.artifacts.geometry import Geometry
from edp_contracts.artifacts.margins import Margins
from edp_contracts.artifacts.report import Report
from edp_contracts.artifacts.solver_runs import SolverRuns
from edp_contracts.artifacts.spatial_model import SpatialModel
from edp_contracts.artifacts.verification import Verification

# Artifact.kind -> payload model. "step" and other binary kinds have no JSON payload.
ARTIFACT_MODELS: dict[str, type[BaseModel]] = {
    "geometry": Geometry,
    "design_graph": DesignGraph,
    "cad_script": CadScript,
    "margins": Margins,
    "solver_runs": SolverRuns,
    "envelope": Envelopes,
    "report": Report,
    "floor_plan_brief": PlanBrief,
    "floor_plan": FloorPlan,
    "plan_checks": PlanChecks,
    "slab_checks": SlabChecks,
    "building_graph": BuildingGraph,
    "building_flows": BuildingFlows,
    "build_sequence": BuildSequence,
    "design_intent": DesignIntent,
    "domain_knowledge": DomainKnowledge,
    "verification": Verification,
    "design_proposals": DesignProposals,
    "spatial_model": SpatialModel,
}

__all__ = [
    "ARTIFACT_MODELS",
    "BuildSequence",
    "BuildingFlows",
    "BuildingGraph",
    "CadScript",
    "DesignGraph",
    "DesignIntent",
    "DomainKnowledge",
    "Verification",
    "DesignProposals",
    "SpatialModel",
    "Envelopes",
    "FloorPlan",
    "Geometry",
    "Margins",
    "PlanBrief",
    "PlanChecks",
    "Report",
    "SlabChecks",
    "SolverRuns",
]
