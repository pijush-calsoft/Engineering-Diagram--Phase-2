"""Verification (stage D6): a floor-plan run against its requirements, and its results against one another.

Requirements come from the pack's ``requirements.json``. Each names the evidence that verifies it in a run
(``rules``, ``slabs``, ``load_balance``, ``flow_issues_absent``, ``sequence_issues_absent``,
``intent_changes_not``, ``relations``, ``knowledge_issues_absent``, ``cross_checks``) and the tests that
verify the code giving that evidence.

Cross-checks recompute what one artifact says from another, so that a fault in one block shows up as a
disagreement rather than passing unseen. See ``edp_contracts.artifacts.verification``.
"""

from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatch

from edp_contracts import SourceLocator
from edp_contracts.artifacts.build_sequence import BuildSequence
from edp_contracts.artifacts.building_flows import BuildingFlows
from edp_contracts.artifacts.building_graph import BuildingGraph
from edp_contracts.artifacts.design_intent import DesignIntent
from edp_contracts.artifacts.domain_knowledge import DomainKnowledge
from edp_contracts.artifacts.floor_plan import FloorPlan, PlanBrief, PlanChecks, SlabChecks
from edp_contracts.artifacts.spatial_model import SpatialModel
from edp_contracts.artifacts.verification import (
    CrossCheck,
    Evidence,
    RequirementResult,
    Verdict,
    Verification,
)
from edp_floorplan.components import BUILDING, level_id
from edp_floorplan.pack import PackJson
from edp_floorplan.structure import Solver

AREA_TOL_M2 = 0.01  # per room: areas are rounded to 0.01 m²
BALANCE_TOL_KN = 0.01
SOLVER_TOL = 0.15  # the slab solver within 15 % of the thin-plate solution for the same panel
TIME_TOL = 0.011  # the build order gives days to two decimals: each end may be off by half of 0.01


class Run:
    """The artifacts of one floor-plan run; any but the plan may be missing."""

    def __init__(
        self,
        plan: FloorPlan,
        plan_uri: str | None = None,
        graph: BuildingGraph | None = None,
        flows: BuildingFlows | None = None,
        sequence: BuildSequence | None = None,
        intent: DesignIntent | None = None,
        knowledge: DomainKnowledge | None = None,
        checks: PlanChecks | None = None,
        slabs: SlabChecks | None = None,
        space: SpatialModel | None = None,
    ) -> None:
        self.plan, self.plan_uri = plan, plan_uri
        self.graph, self.flows, self.sequence = graph, flows, sequence
        self.intent, self.knowledge, self.checks, self.slabs = intent, knowledge, checks, slabs
        self.space = space


# --- cross-checks ---------------------------------------------------------------------------------------


def _ids(items) -> set[str]:  # noqa: ANN001
    return {i.id for i in items}


def _graph_counts(run: Run) -> CrossCheck:
    s = "The component graph has one part for every room, wall, opening, slab and storey of the plan"
    if run.graph is None:
        return CrossCheck(id="graph.parts", statement=s, passed=None, detail="no component graph")
    plan = run.plan
    kinds: dict[str, set[str]] = {}
    for c in run.graph.components:
        kinds.setdefault(c.kind, set()).add(c.id)
    want = {
        "room": _ids(plan.rooms),
        "wall": _ids(plan.walls),
        "opening": _ids(plan.openings),
        "slab": _ids(plan.slabs),
        "level": {level_id(lv.index) for lv in plan.levels},
    }
    off = [
        f"{k}: {len(kinds.get(k, set()) ^ v)} differ ({', '.join(sorted(kinds.get(k, set()) ^ v)[:3])})"
        for k, v in want.items()
        if kinds.get(k, set()) != v
    ]
    return CrossCheck(
        id="graph.parts",
        statement=s,
        passed=not off,
        detail="; ".join(off),
        checked=sum(len(v) for v in want.values()),
    )


def _same_plan(run: Run) -> CrossCheck:
    s = "Every result is about the same plan"
    if run.plan_uri is None:
        return CrossCheck(id="plan.same", statement=s, passed=None, detail="the plan's address is not known")
    named = {
        "component graph": run.graph.plan_uri if run.graph else None,
        "load path": run.flows.plan_uri if run.flows else None,
        "build order": run.sequence.plan_uri if run.sequence else None,
        "design intent": run.intent.plan_uri if run.intent else None,
        "rule base": run.knowledge.plan_uri if run.knowledge else None,
        "rule results": run.checks.plan_uri if run.checks else None,
        "slab checks": run.slabs.plan_uri if run.slabs else None,
    }
    present = {k: v for k, v in named.items() if v is not None}
    off = [f"{k} is about {v}" for k, v in present.items() if v != run.plan_uri]
    return CrossCheck(
        id="plan.same", statement=s, passed=not off, detail="; ".join(off), checked=len(present)
    )


def _areas(run: Run) -> CrossCheck:
    s = "The plan's total floor area is the sum of its rooms"
    q = run.checks.quantities if run.checks else None
    if not q or "total_net_area_m2" not in q:
        return CrossCheck(
            id="areas.total", statement=s, passed=None, detail="no quantities in the rule results"
        )
    rooms = sum(r.area_m2 for r in run.plan.rooms)
    total = float(q["total_net_area_m2"])
    ok = abs(rooms - total) <= AREA_TOL_M2 * max(1, len(run.plan.rooms))
    return CrossCheck(
        id="areas.total",
        statement=s,
        passed=ok,
        checked=len(run.plan.rooms),
        detail=f"rooms {rooms:.2f} m², quantities {total:.2f} m²",
    )


def _balance(run: Run) -> CrossCheck:
    s = "The load put on the building is the load that reaches the foundations"
    if run.flows is None:
        return CrossCheck(id="loads.balance", statement=s, passed=None, detail="no load path")
    b = run.flows.balance
    applied, found = b.applied_kN, b.foundations_kN
    ok = abs(applied - found) <= BALANCE_TOL_KN
    # Recomputed from the transfers: what goes into the foundations.
    members = {m.id: m for m in run.flows.members}
    into = sum(
        t.load_kN
        for t in run.flows.transfers
        if t.target in members and members[t.target].kind in {"strip_foundation", "pad_foundation"}
    )
    ok = ok and abs(into - found) <= BALANCE_TOL_KN * max(1, len(run.flows.transfers))
    return CrossCheck(
        id="loads.balance",
        statement=s,
        passed=ok,
        checked=len(run.flows.transfers),
        detail=f"applied {applied:.1f} kN, foundations {found:.1f} kN, transfers into them {into:.1f} kN",
    )


def _built_once(run: Run) -> CrossCheck:
    s = "Every room, wall, opening, slab and inferred member is built by exactly one task"
    if run.sequence is None:
        return CrossCheck(id="build.once", statement=s, passed=None, detail="no build order")
    plan = run.plan
    want = _ids(plan.rooms) | _ids(plan.walls) | _ids(plan.openings) | _ids(plan.slabs)
    if run.flows is not None:
        want |= _ids(run.flows.members)
    count = Counter(t.part for t in run.sequence.tasks if t.part)
    missing = sorted(want - set(count))
    twice = sorted(p for p, n in count.items() if n > 1)
    extra = sorted(set(count) - want)
    off = [
        f"{label}: {', '.join(v[:3])}"
        for label, v in (("not built", missing), ("built twice", twice), ("not in the plan", extra))
        if v
    ]
    return CrossCheck(id="build.once", statement=s, passed=not off, detail="; ".join(off), checked=len(want))


def _built_after(run: Run) -> CrossCheck:
    s = "Every task starts after each task it waits for has finished, plus any curing wait"
    if run.sequence is None:
        return CrossCheck(id="build.after", statement=s, passed=None, detail="no build order")
    tasks = {t.id: t for t in run.sequence.tasks}
    off, n = [], 0
    for t in run.sequence.tasks:
        for a in t.after:
            n += 1
            before = tasks.get(a.task)
            if before is None:
                off.append(f"{t.id} waits for {a.task}, which is not a task")
            elif t.start_day + TIME_TOL < before.finish_day + a.lag_days:
                off.append(f"{t.id} starts on day {t.start_day:g}, before {a.task} is done and cured")
    return CrossCheck(id="build.after", statement=s, passed=not off, detail="; ".join(off[:3]), checked=n)


def _rules_cover(run: Run) -> CrossCheck:
    s = "Every rule with a value has a result for every part it names, and every result is a known rule"
    if run.knowledge is None or run.checks is None:
        return CrossCheck(
            id="rules.cover", statement=s, passed=None, detail="no rule base or no rule results"
        )
    got = {(r.rule, r.element) for r in run.checks.results}
    want = {(k.id, p) for k in run.knowledge.rules if k.comparison != "exists" for p in k.parts}
    known = {k.id for k in run.knowledge.rules}
    missing = sorted(f"{r}@{e}" for r, e in want - got)
    unknown = sorted({r for r, _ in got if r not in known})
    off = [
        f"{label}: {', '.join(v[:3])}"
        for label, v in (("no result", missing), ("not in the rule base", unknown))
        if v
    ]
    return CrossCheck(id="rules.cover", statement=s, passed=not off, detail="; ".join(off), checked=len(want))


def _parts_known(run: Run) -> CrossCheck:
    s = "Every part an intent or a rule names is in the component graph or the load path"
    if run.graph is None:
        return CrossCheck(id="parts.known", statement=s, passed=None, detail="no component graph")
    known = _ids(run.graph.components) | {BUILDING}
    if run.flows is not None:
        known |= _ids(run.flows.members)
    named: list[tuple[str, str]] = []
    if run.intent is not None:
        named += [(i.id, p) for i in run.intent.intents for p in i.parts]
    if run.knowledge is not None:
        named += [(k.id, p) for k in run.knowledge.rules for p in k.parts]
    off = sorted({f"{p} (in {who})" for who, p in named if p not in known})
    return CrossCheck(
        id="parts.known", statement=s, passed=not off, detail="; ".join(off[:3]), checked=len(named)
    )


def _sources(run: Run) -> CrossCheck:
    s = "Every room, wall, opening, storey and rule result traces to a source"
    plan = run.plan
    items = [("room", r.id, r.sources) for r in plan.rooms] + [("wall", w.id, w.sources) for w in plan.walls]
    items += [("opening", o.id, o.sources) for o in plan.openings]
    items += [("storey", level_id(lv.index), lv.sources) for lv in plan.levels]
    if run.checks is not None:
        items += [("rule result", f"{r.rule}@{r.element}", r.sources) for r in run.checks.results]
    off = [f"{k} {i}" for k, i, src in items if not src]
    return CrossCheck(
        id="sources.all", statement=s, passed=not off, detail="; ".join(off[:3]), checked=len(items)
    )


def _solver(run: Run) -> CrossCheck:
    s = f"The slab solver agrees with the thin-plate solution within {SOLVER_TOL:.0%} on every panel"
    if run.slabs is None:
        return CrossCheck(id="slabs.solver", statement=s, passed=None, detail="no slab checks")
    off = [
        f"{p.id}: {p.deflection_mm:.2f} mm against {p.navier_mm:.2f} mm"
        for p in run.slabs.panels
        if p.navier_mm > 0 and abs(p.deflection_mm - p.navier_mm) > SOLVER_TOL * p.navier_mm
    ]
    return CrossCheck(
        id="slabs.solver",
        statement=s,
        passed=not off,
        detail="; ".join(off[:3]),
        checked=len(run.slabs.panels),
    )


def _space(run: Run) -> CrossCheck:
    """Stage D8: what Pascal's checks and ours both measure (clear heights, rooms over rooms, the rooms that
    can be walked to) agrees, and every room of the plan has a volume."""
    s = "Pascal Editor's checks and ours agree on the plan in three dimensions, and every room has a volume"
    if run.space is None:
        return CrossCheck(id="space.agree", statement=s, passed=None, detail="no spatial model")
    off = [f"{g.id}: {g.detail}" for g in run.space.agreements if g.agree is False]
    missing = sorted({r.id for r in run.plan.rooms} - {sp.room for sp in run.space.spaces})
    if missing:
        off.append(f"no volume for {', '.join(missing[:5])}")
    if run.space.engine is None:
        return CrossCheck(
            id="space.agree",
            statement=s,
            passed=None if not off else False,
            detail="; ".join([*off, "Pascal did not run"]),
            checked=len(run.space.spaces),
        )
    return CrossCheck(
        id="space.agree",
        statement=s,
        passed=not off,
        detail="; ".join(off[:3]),
        checked=sum(g.checked for g in run.space.agreements) + len(run.space.spaces),
    )


CROSS_CHECKS: list[Callable[[Run], CrossCheck]] = [
    _graph_counts,
    _same_plan,
    _areas,
    _balance,
    _built_once,
    _built_after,
    _rules_cover,
    _parts_known,
    _sources,
    _solver,
    _space,
]


def cross_checks(run: Run) -> list[CrossCheck]:
    return [fn(run) for fn in CROSS_CHECKS]


# --- requirements ---------------------------------------------------------------------------------------


def _evidence(run: Run, spec: dict, crosses: list[CrossCheck]) -> list[Evidence]:
    out: list[Evidence] = []
    if "rules" in spec and run.checks is not None:
        for r in run.checks.results:
            if any(fnmatch(r.rule, pat) for pat in spec["rules"]):
                out.append(
                    Evidence(kind="rule", ref=f"{r.rule}@{r.element}", passed=r.passed, message=r.message)
                )
    if spec.get("slabs") and run.slabs is not None:
        for p in run.slabs.panels:
            ok = p.deflection_mm <= p.limit_mm
            out.append(
                Evidence(
                    kind="slab",
                    ref=p.id,
                    passed=ok,
                    message=f"{p.room_name}: {p.deflection_mm:.2f} mm, limit {p.limit_mm:.2f} mm",
                )
            )
    if spec.get("load_balance") and run.flows is not None:
        b = run.flows.balance
        out.append(
            Evidence(
                kind="load_balance",
                ref="balance",
                passed=abs(b.difference_kN) <= BALANCE_TOL_KN,
                message=f"{b.applied_kN:.1f} kN applied, {b.foundations_kN:.1f} kN at the foundations",
            )
        )
    for key, kind, issues in (
        ("flow_issues_absent", "flow_issue", run.flows.issues if run.flows else None),
        ("sequence_issues_absent", "sequence_issue", run.sequence.issues if run.sequence else None),
        ("knowledge_issues_absent", "knowledge_issue", run.knowledge.issues if run.knowledge else None),
    ):
        if key not in spec or issues is None:
            continue
        for code in spec[key]:
            found = [i.message for i in issues if i.code == code]
            out.append(
                Evidence(
                    kind=kind,
                    ref=code,
                    passed=not found,
                    message="; ".join(found[:3]) if found else f"no {code}",
                )
            )
    if "intent_changes_not" in spec and run.intent is not None and run.intent.changes:
        bad = [c for c in run.intent.changes if c.verdict in spec["intent_changes_not"]]
        out.append(
            Evidence(
                kind="intent_change",
                ref="changes",
                passed=not bad,
                message="; ".join(f"{c.statement} ({c.before} → {c.after})" for c in bad[:3])
                or f"{len(run.intent.changes)} intents compared, none broken",
            )
        )
    if spec.get("relations") and run.knowledge is not None:
        for rel in run.knowledge.relations:
            out.append(
                Evidence(
                    kind="relation",
                    ref=rel.id,
                    passed=rel.holds is True,
                    message=f"{rel.why}: {rel.statement or rel.expression}",
                )
            )
    if "cross_checks" in spec:
        for c in crosses:
            if c.passed is not None and any(fnmatch(c.id, pat) for pat in spec["cross_checks"]):
                out.append(
                    Evidence(kind="cross_check", ref=c.id, passed=c.passed, message=c.detail or c.statement)
                )
    return out


def requirement_results(run: Run, pack: PackJson, crosses: list[CrossCheck]) -> list[RequirementResult]:
    out: list[RequirementResult] = []
    for req in pack.data.get("requirements") or []:
        evidence = [e for spec in req.get("evidence") or [] for e in _evidence(run, spec, crosses)]
        verdict: Verdict
        note = ""
        if req.get("when") == "change" and (run.intent is None or run.intent.previous_uri is None):
            verdict, note = "not_applicable", "this run is not a change to an earlier plan"
        elif not evidence:
            verdict = "not_evidenced"
            note = (
                f"verified by the validation suite {req['validated_by']}, not per run"
                if req.get("validated_by")
                else "this run gives no evidence for it"
            )
        elif all(e.passed for e in evidence):
            verdict = "met"
        else:
            verdict = "not_met"
        out.append(
            RequirementResult(
                id=req["id"],
                kind=req.get("kind", "design"),
                level=req.get("level", "must"),
                statement=req["statement"],
                verdict=verdict,
                evidence=evidence,
                tests=req.get("tests") or [],
                validated_by=req.get("validated_by"),
                note=note,
            )
        )
    return out


def verify(run: Run, requirements: PackJson | None) -> Verification:
    crosses = cross_checks(run)
    reqs = requirement_results(run, requirements, crosses) if requirements is not None else []
    verdicts = Counter(r.verdict for r in reqs)
    return Verification(
        plan_uri=run.plan_uri,
        requirements=reqs,
        cross_checks=crosses,
        summary={
            "requirements": len(reqs),
            **{v: verdicts.get(v, 0) for v in ("met", "not_met", "not_evidenced", "not_applicable")},
            "cross_checks": len(crosses),
            "cross_checks_passed": sum(1 for c in crosses if c.passed),
            "cross_checks_failed": sum(1 for c in crosses if c.passed is False),
            "cross_checks_not_run": sum(1 for c in crosses if c.passed is None),
        },
        sources=[requirements.locator()] if requirements is not None else [],
    )


def analyse(
    plan: FloorPlan,
    pack: str = "residential",
    plan_uri: str = "mem://plan",
    brief: PlanBrief | None = None,
    brief_source: SourceLocator | None = None,
    solve: Solver | None = None,
    previous: DesignIntent | None = None,
    previous_uri: str | None = None,
) -> Run:
    """Every analysis of stages B and D1 to D5 and D8 for one plan, as the blocks would write them; the slabs
    by the thin-plate solution unless ``solve`` is given; Pascal's checks when its adapter is built. Used by
    the validation suite and the tests."""
    from edp_floorplan.components import building_graph
    from edp_floorplan.flows import building_flows
    from edp_floorplan.intent import design_intent
    from edp_floorplan.knowledge import domain_knowledge, load_pack
    from edp_floorplan.pack import load_json, load_layout
    from edp_floorplan.rules import check_rules
    from edp_floorplan.sequence import build_sequence
    from edp_floorplan.space import spatial_model
    from edp_floorplan.structure import check_slabs

    rules = load_json(pack, "rules.json")
    graph = building_graph(plan, plan_uri)
    flows = building_flows(
        plan, graph, load_json(pack, "structure.json"), load_json(pack, "flows.json"), plan_uri
    )
    sequence = build_sequence(plan, graph, flows, load_json(pack, "sequence.json"), plan_uri)
    knowledge = domain_knowledge(load_pack(pack), plan, plan_uri)
    tolerance = load_layout(pack)["target_area_tolerance"]
    intent = design_intent(
        plan,
        graph,
        flows,
        rules,
        brief,
        brief_source,
        tolerance,
        previous=previous,
        plan_uri=plan_uri,
        previous_uri=previous_uri or (f"previous://{plan_uri}" if previous is not None else None),
        knowledge=knowledge,
    )
    checks = check_rules(plan, rules, plan_uri, knowledge)
    slabs = check_slabs(plan, load_json(pack, "structure.json"), plan_uri, solve or (lambda *_: None))
    kinds = load_json(pack, "knowledge.json").data.get("room_types", {})
    space = spatial_model(plan, kinds, load_layout(pack), load_json(pack, "space.json"), flows, plan_uri)
    return Run(plan, plan_uri, graph, flows, sequence, intent, knowledge, checks, slabs, space)
