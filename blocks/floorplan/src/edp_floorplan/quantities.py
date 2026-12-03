"""Areas and quantities of a plan: a room schedule and totals per level (plain arithmetic, no rules).

Release 1 floor-plan phase B adds the checks (room and layout rules, structure); this module only
measures.
"""

import math
from typing import Any

from edp_contracts.artifacts.floor_plan import FloorPlan


def _length(start: tuple[float, float], end: tuple[float, float]) -> float:
    return math.hypot(end[0] - start[0], end[1] - start[1])


def quantities(plan: FloorPlan) -> dict[str, Any]:
    width, depth = plan.footprint
    levels: list[dict[str, Any]] = []
    slabs = {s.level: s for s in plan.slabs}
    for lv in plan.levels:
        rooms = [r for r in plan.rooms if r.level == lv.index]
        walls = [w for w in plan.walls if w.level == lv.index]
        ops = [o for o in plan.openings if o.level == lv.index]
        # Gross area: the level's own floor slab outline (an upper floor may be larger, cantilevered), else
        # the plan's footprint.
        gross = width * depth
        slab = slabs.get(lv.index)
        if slab is not None and len(slab.polygon) >= 3:
            p = slab.polygon
            gross = (
                abs(
                    sum(
                        p[k][0] * p[(k + 1) % len(p)][1] - p[(k + 1) % len(p)][0] * p[k][1]
                        for k in range(len(p))
                    )
                )
                / 2
            )
        levels.append(
            {
                "level": lv.index,
                "name": lv.name,
                "gross_area_m2": round(gross / 1e6, 2),
                "net_area_m2": round(sum(r.area_m2 for r in rooms), 2),
                "rooms": [
                    {
                        "id": r.id,
                        "name": r.name,
                        "type": r.type,
                        "area_m2": r.area_m2,
                        "target_area_m2": r.target_area_m2,
                    }
                    for r in rooms
                ],
                "exterior_wall_m": round(sum(_length(w.start, w.end) for w in walls if w.exterior) / 1000, 2),
                "interior_wall_m": round(
                    sum(_length(w.start, w.end) for w in walls if not w.exterior) / 1000, 2
                ),
                "doors": sum(1 for o in ops if o.kind != "window"),
                "windows": sum(1 for o in ops if o.kind == "window"),
                "glazing_m2": round(sum(o.width * o.height for o in ops if o.kind == "window") / 1e6, 2),
            }
        )
    return {
        "footprint_m": [round(width / 1000, 3), round(depth / 1000, 3)],
        "levels": levels,
        "total_gross_area_m2": round(sum(lv["gross_area_m2"] for lv in levels), 2),
        "total_net_area_m2": round(sum(lv["net_area_m2"] for lv in levels), 2),
    }
