"""Foresight (stage D7, OD-90): looking several edits ahead before proposing.

One edit at a time can miss a design that needs two: moving one room may change nothing until a second
room moves too, and a step that costs something now may open a better plan after it. ``foresee`` searches
the tree of edit sequences built from the moves the engine and the model proposed:

- each node is a brief, reached by a sequence of edits from the current one, laid out and measured on the
  whole design like any proposal;
- children apply one more move; a move that touches a fixed value, repeats an edit already on the path,
  or reaches a brief already seen (the same edits in another order) is pruned, so each combination is
  measured once whatever order it was reached in;
- a brief the layout refuses is pruned;
- each level keeps the ``beam`` best nodes: first those that change least of what the person asked for at
  the start of the project, then by the measures in tier order (must, then should, then cost), so a node
  worse now on a cost measure can still be kept if it is better on a must or should one.

The best multi-step paths are then disposed of like any proposal against the current design, with the
plan after each step, so the person sees where a path goes and what each step does. Deterministic: moves,
children and ties are taken in a fixed order.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from edp_contracts.artifacts.design_intent import DesignIntent
from edp_contracts.artifacts.design_proposals import Disposition, Foresight, Path, PathStep, Proposal
from edp_floorplan.layout import LayoutError
from edp_floorplan.pack import PACK, PackError
from edp_floorplan.proposals import (
    MEASURES,
    Assessed,
    EditError,
    _rank_key,
    apply_edit,
    assess_cached,
    brief_key,
    describe,
    dispose,
    proposal,
    touches,
)

DEPTH = 2
BEAM = 4
MAX_MOVES = 12
MAX_PATHS = 5


def score(values: dict[str, float | None]) -> tuple[float, ...]:
    """Lower is better: every measure in tier order, a measure where higher is better negated."""
    out = []
    for k, _label, _unit, _tier, better in sorted(
        MEASURES, key=lambda m: {"must": 0, "should": 1, "cost": 2}[m[3]]
    ):
        v = values.get(k)
        out.append(float("inf") if v is None else (-v if better == "higher" else v))
    return tuple(out)


@dataclass
class Node:
    edits: list[str]
    a: Assessed
    steps: list[PathStep]
    stated: int = 0  # edits on the path that change what the person asked for at the start


def foresee(
    base: Assessed,
    moves: Iterable[Proposal],
    locked: Iterable[str] = (),
    previous: DesignIntent | None = None,
    origin: DesignIntent | None = None,
    pack: str = PACK,
    depth: int = DEPTH,
    beam: int = BEAM,
    cache: dict[str, Assessed] | None = None,
    stated: Iterable[str] = (),
) -> Foresight:
    """Search edit sequences up to ``depth`` long from ``base`` and dispose of the best multi-step paths."""
    cache = {} if cache is None else cache
    fixed, said = set(locked), set(stated)
    usable = {tuple(m.edits) for m in moves if m.edits and not any(touches(e) & fixed for e in m.edits)}
    steps = [list(s) for s in sorted(usable)][:MAX_MOVES]
    seen = {brief_key(base.brief)}
    frontier = [Node([], base, [])]
    pool: list[Node] = []
    explored = pruned = 0
    for _ in range(depth):
        children: list[Node] = []
        for node in frontier:
            for step in steps:
                if any(e in node.edits for e in step):
                    pruned += 1
                    continue
                brief = node.a.brief
                try:
                    for e in step:
                        brief = apply_edit(brief, e)
                except EditError:
                    pruned += 1
                    continue
                key = brief_key(brief)
                if key in seen:
                    pruned += 1
                    continue
                seen.add(key)
                try:
                    a = assess_cached(brief, pack, previous, origin, cache)
                except (LayoutError, PackError):
                    pruned += 1
                    continue
                explored += 1
                ps = [PathStep(edit=e, change=describe(e)) for e in step]
                ps[-1].values = [a.values[k] for k, *_ in MEASURES]
                hits = sum(1 for e in step if touches(e) & said)
                children.append(Node([*node.edits, *step], a, [*node.steps, *ps], node.stated + hits))
        # Paths that keep to what the person asked for at the start come first, then the whole design.
        children.sort(key=lambda n: (n.stated, score(n.a.values), n.edits))
        pruned += max(0, len(children) - beam)
        frontier = children[:beam]
        pool.extend(children[:beam])
        if not frontier:
            break
    paths: list[Path] = []
    for node in pool:
        if len(node.steps) < 2:
            continue
        p = proposal("engine", node.edits, why="found by looking ahead: these edits together")
        d: Disposition = dispose(p, base, locked, previous, pack, origin=origin, cache=cache, stated=stated)
        if d.decision != "rejected":
            paths.append(Path(edits=node.edits, steps=node.steps, disposition=d))
    paths.sort(key=lambda x: _rank_key(x.disposition))
    return Foresight(depth=depth, beam=beam, explored=explored, pruned=pruned, paths=paths[:MAX_PATHS])
