"""The order a floor plan is designed in and built in (stage D3).

Reads the ``floor_plan``, its ``building_graph`` (stage D1), its ``building_flows`` (stage D2) and the pack's
``sequence.json``. See ``edp_contracts.artifacts.build_sequence`` for what the result means.

The build order is the load path read upwards: whatever carries a load is built before what it carries.
Site conventions from the pack add the rest (the ground slab after the foundations, walls on their floor
slab, a slab after the lintels under it, doors and windows once the roof is on, fit-out once a room is
closed in). The schedule is a first estimate with placeholder rates, not a construction programme.
"""

import heapq
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Literal

from edp_contracts.artifacts.build_sequence import (
    After,
    BuildSequence,
    BuildTask,
    DesignLoop,
    DesignPhase,
    SequenceIssue,
    Stage,
    TaskKind,
)
from edp_contracts.artifacts.building_flows import BuildingFlows
from edp_contracts.artifacts.building_graph import BuildingGraph
from edp_contracts.artifacts.floor_plan import FloorPlan, Point
from edp_floorplan.geometry import axis
from edp_floorplan.pack import PackError, PackJson

SET_OUT = "T.set_out"
ASSUMPTIONS = [
    "Whatever carries a load is built before what it carries (the stage D2 load path read upwards).",
    "Site conventions come from the pack and can be turned off one by one.",
    "Durations are a quantity over a placeholder output rate for one crew; they are not a programme.",
    "Every task that can start does start: no limit on crews or plant (no resource levelling).",
    "Nothing is built on a new slab or foundation until the pack's curing wait has passed.",
    "Rooms are fitted out once their walls, doors, windows and the slab over them are in.",
]

# Design phases in conventional order: what each decides and the component kinds it decides.
PHASES: list[tuple[str, str, str, tuple[str, ...]]] = [
    (
        "spaces",
        "Spaces",
        "the building, its storeys and its rooms: sizes, uses and how they sit together",
        ("building", "level", "room"),
    ),
    (
        "enclosure",
        "Enclosure",
        "the walls around and between the rooms, and their thickness",
        ("wall", "wall_segment"),
    ),
    ("openings", "Openings", "doors and windows: where they go and how wide", ("opening",)),
    ("floors", "Floors and roof", "the slabs over each storey", ("slab",)),
    (
        "load_path",
        "Load path",
        "beams, columns and lintels that take loads the walls cannot",
        ("beam", "column", "lintel"),
    ),
    ("foundations", "Foundations", "what the building stands on", ("strip_foundation", "pad_foundation")),
]


@dataclass(frozen=True)
class Settings:
    conventions: dict[str, bool]
    cure_slab: float
    cure_foundation: float
    rates: dict[str, float]


def settings(pack: PackJson) -> Settings:
    d = pack.data
    try:
        conv = {k: bool(v) for k, v in d["conventions"].items() if isinstance(v, bool)}
        rates = {k: float(v) for k, v in d["rates"].items() if isinstance(v, int | float)}
        for need in (
            "set_out_days",
            "foundation_m_per_day",
            "pad_days",
            "ground_slab_m2_per_day",
            "wall_m2_per_day",
            "column_days",
            "beam_days",
            "lintel_days",
            "slab_m2_per_day",
            "opening_days",
            "fit_out_m2_per_day",
        ):
            if rates.get(need, 0) <= 0:
                raise ValueError(f"rates.{need} must be a number above 0")
        return Settings(
            conventions=conv,
            cure_slab=float(d["curing_days"]["slab"]),
            cure_foundation=float(d["curing_days"]["foundation"]),
            rates=rates,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise PackError(f"sequence.json is missing or has a bad value: {exc}") from exc


def _area(poly: list[Point]) -> float:
    """Polygon area in m2 (points in mm)."""
    a = 0.0
    for i in range(len(poly)):
        (x0, y0), (x1, y1) = poly[i - 1], poly[i]
        a += x0 * y1 - x1 * y0
    return abs(a) / 2 / 1e6


def task_id(part: str) -> str:
    return f"T.{part}"


@dataclass
class _Task:
    id: str
    kind: TaskKind
    name: str
    part: str | None
    level: int | None
    stage: str
    quantity: float | None
    unit: str | None
    duration: float
    after: dict[str, After] = field(default_factory=dict)


class _Order:
    def __init__(self, plan: FloorPlan, graph: BuildingGraph, flows: BuildingFlows, s: Settings) -> None:
        self.plan, self.graph, self.flows, self.s = plan, graph, flows, s
        self.tasks: dict[str, _Task] = {}
        self.issues: list[SequenceIssue] = []
        self.levels = sorted(lv.index for lv in plan.levels)
        self.ground = self.levels[0] if self.levels else 0
        self.level_name = {lv.index: lv.name for lv in plan.levels}
        self.stage_names: dict[str, tuple[int, str]] = {}
        self.components = {c.id: c for c in graph.components}
        self.members = {m.id: m for m in flows.members}

    def on(self, conv: str) -> bool:
        return self.s.conventions.get(conv, True)

    def stage(self, sid: str, order: int, name: str) -> str:
        self.stage_names.setdefault(sid, (order, name))
        return sid

    def add(self, t: _Task) -> None:
        self.tasks[t.id] = t

    def after(
        self, tid: str, before: str, reason: str, kind: Literal["support", "convention"], lag: float = 0.0
    ) -> None:
        t = self.tasks.get(tid)
        if t is None or before not in self.tasks or before == tid:
            return
        old = t.after.get(before)
        if old is None or lag > old.lag_days:
            t.after[before] = After(task=before, reason=reason, kind=kind, lag_days=lag)

    def lag_for(self, before: str) -> float:
        k = self.tasks[before].kind
        if k in ("slab", "ground_slab"):
            return self.s.cure_slab
        if k == "foundation":
            return self.s.cure_foundation
        return 0.0

    # -- tasks --------------------------------------------------------------------------------------

    def build_tasks(self) -> None:
        r = self.s.rates
        n = len(self.levels)
        self.add(
            _Task(
                SET_OUT,
                "set_out",
                "Set out the building",
                None,
                None,
                self.stage("S.set_out", 0, "Setting out"),
                None,
                None,
                r["set_out_days"],
            )
        )
        for m in self.flows.members:
            if m.kind == "strip_foundation":
                q = float(m.attributes.get("length_mm", 0)) / 1000
                self.add(
                    _Task(
                        task_id(m.id),
                        "foundation",
                        f"Dig and cast {_lower(m.name)}",
                        m.id,
                        m.level,
                        self.stage("S.foundations", 1, "Foundations"),
                        round(q, 2),
                        "m",
                        q / r["foundation_m_per_day"],
                    )
                )
            elif m.kind == "pad_foundation":
                self.add(
                    _Task(
                        task_id(m.id),
                        "foundation",
                        f"Dig and cast {_lower(m.name)}",
                        m.id,
                        m.level,
                        self.stage("S.foundations", 1, "Foundations"),
                        1,
                        "no.",
                        r["pad_days"],
                    )
                )
        for sl in self.plan.slabs:
            area = _area(sl.polygon)
            if sl.level == self.ground:
                self.add(
                    _Task(
                        task_id(sl.id),
                        "ground_slab",
                        "Cast the ground slab",
                        sl.id,
                        sl.level,
                        self.stage("S.ground_slab", 2, "Ground slab"),
                        round(area, 2),
                        "m2",
                        area / r["ground_slab_m2_per_day"],
                    )
                )
            elif sl.id in self.components:
                below = sl.level - 1
                roof = sl.level >= n + self.ground
                name = (
                    "Cast the roof slab"
                    if roof
                    else f"Cast the floor slab of {self.level_name.get(sl.level, sl.level)}"
                )
                label = "Roof slab" if roof else f"Floor slab, {self.level_name.get(sl.level, sl.level)}"
                self.add(
                    _Task(
                        task_id(sl.id),
                        "slab",
                        name,
                        sl.id,
                        sl.level,
                        self.stage(f"S.slab.{sl.level}", 4 + 2 * (below - self.ground), label),
                        round(area, 2),
                        "m2",
                        area / r["slab_m2_per_day"],
                    )
                )
        holes: dict[str, float] = defaultdict(float)
        for o in self.plan.openings:
            holes[o.wall] += o.width * o.height / 1e6
        for w in self.plan.walls:
            if w.id not in self.components:
                continue
            area = max(0.0, axis(w).length * w.height / 1e6 - holes[w.id])
            self.add(
                _Task(
                    task_id(w.id),
                    "wall",
                    f"Build wall {w.id}",
                    w.id,
                    w.level,
                    self.storey(w.level),
                    round(area, 2),
                    "m2",
                    area / r["wall_m2_per_day"],
                )
            )
        for m in self.flows.members:
            if m.kind == "column":
                self.add(
                    _Task(
                        task_id(m.id),
                        "column",
                        f"Cast column {m.id}",
                        m.id,
                        m.level,
                        self.storey(m.level or 0),
                        1,
                        "no.",
                        r["column_days"],
                    )
                )
            elif m.kind == "beam":
                self.add(
                    _Task(
                        task_id(m.id),
                        "beam",
                        f"Cast beam {m.id}",
                        m.id,
                        m.level,
                        self.storey(m.level or 0),
                        round(float(m.attributes.get("length_mm", 0)) / 1000, 2),
                        "m",
                        r["beam_days"],
                    )
                )
            elif m.kind == "lintel":
                self.add(
                    _Task(
                        task_id(m.id),
                        "lintel",
                        f"Set the lintel over {m.host}",
                        m.id,
                        m.level,
                        self.storey(m.level or 0),
                        1,
                        "no.",
                        r["lintel_days"],
                    )
                )
        last = 3 + 2 * n
        for o in self.plan.openings:
            what = {"door": "door", "entrance": "entrance door", "window": "window"}[o.kind]
            self.add(
                _Task(
                    task_id(o.id),
                    "opening",
                    f"Fit the {what} {o.id}",
                    o.id,
                    o.level,
                    self.stage("S.openings", last, "Doors and windows"),
                    1,
                    "no.",
                    r["opening_days"],
                )
            )
        for rm in self.plan.rooms:
            self.add(
                _Task(
                    task_id(rm.id),
                    "fit_out",
                    f"Fit out {rm.name}",
                    rm.id,
                    rm.level,
                    self.stage("S.fit_out", last + 1, "Fit-out"),
                    round(rm.area_m2, 2),
                    "m2",
                    rm.area_m2 / r["fit_out_m2_per_day"],
                )
            )

    def storey(self, level: int) -> str:
        return self.stage(
            f"S.storey.{level}",
            3 + 2 * (level - self.ground),
            f"Walls and columns, {self.level_name.get(level, f'level {level}')}",
        )

    # -- order --------------------------------------------------------------------------------------

    def link(self) -> None:
        tasks = self.tasks
        for t in tasks.values():
            if t.kind == "foundation":
                self.after(t.id, SET_OUT, "dug where the setting out marks it", "convention")
        # The load path read upwards: a part is built after whatever it passes its load to.
        for tr in self.flows.transfers:
            src, tgt = task_id(tr.source), task_id(tr.target)
            if src in tasks and tgt in tasks:
                what = self.name_of(tr.target)
                self.after(
                    src,
                    tgt,
                    f"stands on {what}" if tasks[src].kind != "slab" else f"rests on {what}",
                    "support",
                    self.lag_for(tgt),
                )
        slabs = {sl.level: task_id(sl.id) for sl in self.plan.slabs if task_id(sl.id) in tasks}
        ground = slabs.get(self.ground)
        if ground and self.on("ground_slab_after_foundations"):
            for t in tasks.values():
                if t.kind == "foundation":
                    self.after(
                        ground, t.id, "cast once the foundations are in", "convention", self.lag_for(t.id)
                    )
        if self.on("walls_on_floor_slab"):
            for t in tasks.values():
                if t.kind in ("wall", "column") and t.level in slabs:
                    floor = slabs[t.level]
                    self.after(t.id, floor, "built on its floor slab", "convention", self.lag_for(floor))
        by_part = {t.part: t.id for t in tasks.values() if t.part}
        openings = {o.id: o for o in self.plan.openings}
        for m in self.flows.members:
            if m.kind == "lintel" and m.host in openings and task_id(m.id) in tasks:
                wall = openings[m.host].wall
                if wall in by_part:
                    self.after(
                        task_id(m.id),
                        by_part[wall],
                        f"set as wall {wall} reaches the top of the opening",
                        "support",
                    )
        lintels_in: dict[str, list[str]] = defaultdict(list)
        for m in self.flows.members:
            if m.kind == "lintel" and m.host in openings:
                lintels_in[openings[m.host].wall].append(task_id(m.id))
        for t in tasks.values():
            if t.kind != "slab":
                continue
            under = [a.task for a in t.after.values() if tasks[a.task].kind == "wall"]
            if not under:  # every panel an opening: still after the storey under it
                under = [x.id for x in tasks.values() if x.kind == "wall" and x.level == (t.level or 0) - 1]
                for u in under:
                    self.after(t.id, u, "the storey under it is built first", "convention")
            if self.on("slab_after_lintels"):
                for u in under:
                    part = tasks[u].part or ""
                    for lt in lintels_in.get(part, []):
                        self.after(
                            t.id, lt, f"the lintels in wall {part} carry the wall it rests on", "convention"
                        )
        roof = max(
            (sl for sl in self.plan.slabs if task_id(sl.id) in tasks), key=lambda sl: sl.level, default=None
        )
        for o in self.plan.openings:
            tid = task_id(o.id)
            lt = task_id(f"{o.id}.LT")
            if lt in tasks:
                self.after(tid, lt, "the lintel over it is in", "support")
            elif o.wall in by_part:
                self.after(tid, by_part[o.wall], f"wall {o.wall} is built", "support")
            if roof is not None and roof.level > self.ground and self.on("openings_after_roof"):
                self.after(
                    tid, task_id(roof.id), "fitted once the roof is on and the building is dry", "convention"
                )
        if self.on("fit_out_after_closed_in"):
            for lk in self.graph.links:
                if lk.relation == "bounds" and lk.target in self.components and task_id(lk.target) in tasks:
                    self.after(
                        task_id(lk.target),
                        task_id(lk.source),
                        f"wall {lk.source} around it is built",
                        "convention",
                    )
                elif lk.relation in ("connects", "lights") and task_id(lk.target) in tasks:
                    self.after(
                        task_id(lk.target),
                        task_id(lk.source),
                        f"{self.name_of(lk.source)} is fitted",
                        "convention",
                    )
                elif lk.relation == "covers":
                    self.after(
                        task_id(lk.target),
                        task_id(lk.source),
                        f"{self.name_of(lk.source)} is over it",
                        "convention",
                    )
            for rm in self.plan.rooms:
                room_floor = slabs.get(rm.level)
                if room_floor:
                    self.after(task_id(rm.id), room_floor, "its floor slab is in", "convention")
                if roof is not None and rm.level == max(self.levels, default=0):
                    self.after(task_id(rm.id), task_id(roof.id), "the roof is over it", "convention")
        if self.on("one_crew_per_wall_line"):
            self.wall_lines()
        for t in tasks.values():  # anything left with nothing before it starts after the setting out
            if not t.after and t.id != SET_OUT:
                self.after(t.id, SET_OUT, "after the setting out", "convention")

    def wall_lines(self) -> None:
        """One wall drawn in pieces (an ``inline`` junction in the graph) is built, and dug, by one crew from
        one end to the other: each piece after the one before it along the line. Without this the pieces
        would be built side by side and the same wall would take less time drawn in pieces than whole
        (found by the validation suite, stage D6)."""
        walls = {w.id: w for w in self.plan.walls}
        pairs = [
            (lk.source, lk.target)
            for lk in self.graph.links
            if lk.relation == "joins" and lk.attributes.get("kind") == "inline"
            and lk.source in walls and lk.target in walls
        ]  # fmt: skip
        for a, b in pairs:
            first, then = sorted((walls[a], walls[b]), key=lambda w: min(tuple(w.start), tuple(w.end)))
            self.after(task_id(then.id), task_id(first.id), f"the same wall line as {first.id}, one crew",
                       "convention")  # fmt: skip
            fa, fb = task_id(f"F.{first.id}"), task_id(f"F.{then.id}")
            if fa in self.tasks and fb in self.tasks:
                self.after(fb, fa, f"the same wall line as {first.id}, one crew", "convention")

    def name_of(self, part: str) -> str:
        c = self.components.get(part)
        if c is not None:
            return _lower(c.name) if c.kind == "slab" else c.name
        m = self.members.get(part)
        return _lower(m.name) if m is not None else part

    # -- schedule -----------------------------------------------------------------------------------

    def schedule(self) -> tuple[list[BuildTask], list[Stage], float, list[str]]:
        tasks = self.tasks
        succ: dict[str, list[str]] = defaultdict(list)
        indeg = {tid: 0 for tid in tasks}
        for t in tasks.values():
            for a in t.after:
                succ[a].append(t.id)
                indeg[t.id] += 1
        heap = [tid for tid, d in indeg.items() if d == 0]
        heapq.heapify(heap)
        order: list[str] = []
        while heap:
            tid = heapq.heappop(heap)
            order.append(tid)
            for s in succ[tid]:
                indeg[s] -= 1
                if indeg[s] == 0:
                    heapq.heappush(heap, s)
        stuck = [tid for tid in tasks if tid not in set(order)]
        if stuck:
            self.issues.append(
                SequenceIssue(
                    code="ORDER_CYCLE",
                    component=stuck[0],
                    message=f"{len(stuck)} tasks wait on each other in a loop and "
                    "cannot be ordered: " + ", ".join(sorted(stuck)[:5]),
                )
            )
            for tid in sorted(stuck):  # break the loop: keep only links to tasks already ordered
                done = set(order)
                tasks[tid].after = {k: v for k, v in tasks[tid].after.items() if k in done}
                order.append(tid)
        step: dict[str, int] = {}
        es: dict[str, float] = {}
        ef: dict[str, float] = {}
        for tid in order:
            t = tasks[tid]
            step[tid] = 1 + max((step[a] for a in t.after if a in step), default=0)
            es[tid] = max((ef[a] + v.lag_days for a, v in t.after.items() if a in ef), default=0.0)
            ef[tid] = es[tid] + t.duration
        total = max(ef.values(), default=0.0)
        lf: dict[str, float] = {}
        for tid in reversed(order):
            nxt = [s for s in succ[tid] if s in lf and tid in tasks[s].after]
            lf[tid] = min(
                (lf[s] - tasks[s].duration - tasks[s].after[tid].lag_days for s in nxt), default=total
            )
        out: list[BuildTask] = []
        for tid in order:
            t = tasks[tid]
            fl = lf[tid] - ef[tid]
            out.append(
                BuildTask(
                    id=tid,
                    kind=t.kind,
                    name=t.name,
                    part=t.part,
                    level=t.level,
                    stage=t.stage,
                    step=step[tid],
                    after=sorted(t.after.values(), key=lambda a: a.task),
                    quantity=t.quantity,
                    unit=t.unit,
                    duration_days=_r(t.duration),
                    start_day=_r(es[tid]),
                    finish_day=_r(ef[tid]),
                    float_days=_r(max(0.0, fl)),
                    critical=fl < 1e-6,
                )
            )
        # Stages: their span, and whether every task comes after tasks of the same or earlier stages.
        stages: list[Stage] = []
        for sid, (rank, name) in sorted(self.stage_names.items(), key=lambda kv: kv[1][0]):
            mine = [t for t in out if t.stage == sid]
            if mine:
                stages.append(
                    Stage(
                        id=sid,
                        name=name,
                        order=rank,
                        tasks=len(mine),
                        start_day=min(t.start_day for t in mine),
                        finish_day=max(t.finish_day for t in mine),
                    )
                )
        stage_rank = {sid: r for sid, (r, _) in self.stage_names.items()}
        for bt in out:
            for dep in bt.after:
                a = dep.task
                if stage_rank[tasks[a].stage] > stage_rank[bt.stage]:
                    self.issues.append(
                        SequenceIssue(
                            code="STAGE_OUT_OF_ORDER",
                            component=bt.part or bt.id,
                            message=f"{bt.name} ({self.stage_names[bt.stage][1]}) waits on {tasks[a].name} "
                            f"({self.stage_names[tasks[a].stage][1]}), a later stage",
                        )
                    )
        # The critical path: from the task that finishes last, back through predecessors with no float.
        by_id = {t.id: t for t in out}
        path: list[str] = []
        cur = max((t for t in out if t.critical), key=lambda t: (t.finish_day, t.id), default=None)
        while cur is not None:
            path.append(cur.id)
            cur = next(
                (
                    by_id[a.task]
                    for a in cur.after
                    if by_id[a.task].critical
                    and abs(by_id[a.task].finish_day + a.lag_days - cur.start_day) < 0.02
                ),
                None,
            )
        return out, stages, _r(total), list(reversed(path))

    # -- design order -------------------------------------------------------------------------------

    def design(self) -> tuple[list[DesignPhase], list[DesignLoop]]:
        phase_of: dict[str, int] = {}
        phases: list[DesignPhase] = []
        kinds: dict[str, str] = {c.id: c.kind for c in self.graph.components}
        kinds.update({m.id: m.kind for m in self.flows.members})
        for rank, (pid, name, decides, ks) in enumerate(PHASES, start=1):
            ids = sorted(i for i, k in kinds.items() if k in ks)
            for i in ids:
                phase_of[i] = rank
            phases.append(DesignPhase(id=pid, name=name, order=rank, decides=decides, components=ids))
        loops: dict[tuple[int, int], list] = defaultdict(list)
        for d in self.flows.dependencies:
            a, b = phase_of.get(d.source), phase_of.get(d.target)
            if a is not None and b is not None and a > b:
                loops[(a, b)].append(d)
        out: list[DesignLoop] = []
        for (a, b), deps in sorted(loops.items()):
            src, tgt = PHASES[a - 1], PHASES[b - 1]
            first = deps[0]
            out.append(
                DesignLoop(
                    source_phase=src[0],
                    target_phase=tgt[0],
                    count=len(deps),
                    kinds=sorted({d.kind for d in deps}),
                    example=f"{self.name_of(first.source)} → {self.name_of(first.target)}: {first.reason}",
                    meaning=f"a change in {src[1].lower()} sends the design back to {tgt[1].lower()}",
                )
            )
        return phases, out


def _lower(name: str) -> str:
    """A name inside a sentence: "Beam B1" -> "beam B1" (only the first letter)."""
    return name[:1].lower() + name[1:]


def _r(x: float) -> float:
    return round(x, 2) + 0.0


def build_sequence(
    plan: FloorPlan,
    graph: BuildingGraph,
    flows: BuildingFlows,
    pack: PackJson,
    plan_uri: str | None = None,
    graph_uri: str | None = None,
    flows_uri: str | None = None,
) -> BuildSequence:
    """The plan's build order and schedule, and its design phases with the loops between them."""
    o = _Order(plan, graph, flows, settings(pack))
    o.build_tasks()
    o.link()
    tasks, stages, total, path = o.schedule()
    phases, loops = o.design()
    return BuildSequence(
        plan_uri=plan_uri,
        graph_uri=graph_uri,
        flows_uri=flows_uri,
        tasks=tasks,
        stages=stages,
        total_days=total,
        critical_path=path,
        design_phases=phases,
        design_loops=loops,
        issues=o.issues,
        assumptions=ASSUMPTIONS,
        sources=[pack.locator()],
    )


def summary(seq: BuildSequence) -> dict:
    return {
        "tasks": len(seq.tasks),
        "steps": max((t.step for t in seq.tasks), default=0),
        "stages": len(seq.stages),
        "total_days": seq.total_days,
        "critical_tasks": len(seq.critical_path),
        "design_loops": len(seq.design_loops),
        "issues": len(seq.issues),
    }
