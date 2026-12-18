import { useEffect, useMemo, useState } from "react";
import type { BuildSequence, BuildingFlows, BuildingGraph, FloorPlan, PlanOpening, PlanWall, Point } from "../types";
import type { PartsView } from "./FlowsViews";

// Floor-plan sheet (OD-79): the plan the layout made, one level at a time, drawn from the floor_plan
// artifact in millimetres. Walls are cut at their openings; doors show their swing, windows their glass.
// Clicking a room selects it (the Plan tab shows its row in the room schedule). Clicking a wall selects the
// wall. With the building graph (stage D1), any selected component is outlined: the component itself in full,
// the components linked to it lighter, so a wall shows the rooms it bounds and the openings it hosts. With the
// plan's flows (stage D2), the Loads view draws the inferred beams, columns and foundations of the level, and
// the Routes view draws the selected room's walking route from the entrance. With the build order (stage D3),
// the Build view shows the plan as it stands on the chosen day: what is not built yet is drawn faintly.

type Props = {
  plan: FloorPlan;
  selected: string | null;
  onSelect: (id: string | null) => void;
  graph?: BuildingGraph | null;
  flows?: BuildingFlows | null;
  sequence?: BuildSequence | null;
  buildDay?: number;
  view?: PartsView;
  titleBlock?: React.ReactNode;
};

type Mark = "strong" | "related";

const ROOM_FILL: Record<string, string> = {
  living: "#f3efe4",
  dining: "#f3efe4",
  kitchen: "#eef2e6",
  bedroom: "#e9eef4",
  study: "#e9eef4",
  bathroom: "#e5f0f2",
  wc: "#e5f0f2",
  utility: "#eceeee",
  storage: "#eceeee",
  hall: "#f6f7f6",
  stair: "#ecebe8",
};

type Axis = { o: Point; u: Point; n: Point; len: number };

function axis(w: PlanWall): Axis {
  const dx = w.end[0] - w.start[0];
  const dy = w.end[1] - w.start[1];
  const len = Math.hypot(dx, dy) || 1;
  return { o: w.start, u: [dx / len, dy / len], n: [-dy / len, dx / len], len };
}

function at(a: Axis, s: number, v = 0): Point {
  return [a.o[0] + s * a.u[0] + v * a.n[0], a.o[1] + s * a.u[1] + v * a.n[1]];
}

function solidRuns(w: PlanWall, ops: PlanOpening[]): [number, number][] {
  const a = axis(w);
  const ext = w.exterior ? w.thickness / 2 : 0;
  const runs: [number, number][] = [];
  let s = -ext;
  for (const o of [...ops].sort((p, q) => p.offset - q.offset)) {
    const lo = o.offset - o.width / 2;
    if (lo > s) runs.push([s, lo]);
    s = Math.max(s, o.offset + o.width / 2);
  }
  if (a.len + ext > s) runs.push([s, a.len + ext]);
  return runs;
}

// The centre of a polygon's area (not the average of its corners, which drifts on a stepped outline such as a
// share of an open-plan space).
function centroid(poly: Point[]): Point {
  let a = 0;
  let cx = 0;
  let cy = 0;
  for (let k = 0; k < poly.length; k++) {
    const [x0, y0] = poly[k];
    const [x1, y1] = poly[(k + 1) % poly.length];
    const c = x0 * y1 - x1 * y0;
    a += c;
    cx += (x0 + x1) * c;
    cy += (y0 + y1) * c;
  }
  if (Math.abs(a) < 1e-9) {
    const xs = poly.map((p) => p[0]);
    const ys = poly.map((p) => p[1]);
    return [xs.reduce((s, v) => s + v, 0) / xs.length, ys.reduce((s, v) => s + v, 0) / ys.length];
  }
  return [cx / (3 * a), cy / (3 * a)];
}

export function FloorPlanView({ plan, selected, onSelect, graph, flows, sequence, buildDay = 0, view = "parts", titleBlock }: Props) {
  const [level, setLevel] = useState(0);
  const [W, D] = plan.footprint;
  const lv = plan.levels.find((l) => l.index === level) ?? plan.levels[0];
  // Drawing y runs down: flip the plan's y so north is up.
  const P = (p: Point): string => `${p[0].toFixed(1)},${(D - p[1]).toFixed(1)}`;
  const rooms = plan.rooms.filter((r) => r.level === lv.index);
  const walls = plan.walls.filter((w) => w.level === lv.index);
  const byWall = useMemo(() => {
    const m = new Map<string, PlanOpening[]>();
    for (const o of plan.openings) m.set(o.wall, [...(m.get(o.wall) ?? []), o]);
    return m;
  }, [plan]);
  const roomById = useMemo(() => new Map(plan.rooms.map((r) => [r.id, r])), [plan]);
  const wallById = useMemo(() => new Map(plan.walls.map((w) => [w.id, w])), [plan]);
  const openingById = useMemo(() => new Map(plan.openings.map((o) => [o.id, o])), [plan]);
  const component = useMemo(() => new Map((graph?.components ?? []).map((c) => [c.id, c])), [graph]);
  // The selected component and the components one link away (its parent and children aside, except a wall's
  // openings and solid parts, which are what the wall is made of).
  const marks = useMemo(() => {
    const m = new Map<string, Mark>();
    if (!selected) return m;
    m.set(selected, "strong");
    for (const l of graph?.links ?? []) {
      const other = l.source === selected ? l.target : l.target === selected ? l.source : null;
      if (!other || m.has(other)) continue;
      if (l.relation === "contains" && component.get(selected)?.kind !== "wall") continue;
      m.set(other, "related");
    }
    return m;
  }, [selected, graph, component]);
  // In the Build view: the parts not yet built on the chosen day.
  const unbuilt = useMemo(() => {
    if (view !== "build" || !sequence) return null;
    return new Set(sequence.tasks.filter((t) => t.part && t.finish_day > buildDay + 1e-9).map((t) => t.part!));
  }, [view, sequence, buildDay]);
  const ghost = (id: string) => (unbuilt?.has(id) ? 0.12 : undefined);
  const memberById = useMemo(() => new Map((flows?.members ?? []).map((m) => [m.id, m])), [flows]);
  // A component selected elsewhere (room schedule, component tree, audit trail) may be on another level: show it.
  useEffect(() => {
    if (!selected) return;
    const lvl = roomById.get(selected)?.level ?? component.get(selected)?.level ?? memberById.get(selected)?.level;
    if (lvl !== undefined && lvl !== null) setLevel(lvl);
  }, [selected, roomById, component, memberById]);
  // The selected room's route from the entrance, as points with their level: door centres, stair rooms' centres
  // at each end of the flight, and the room's centre.
  const route = useMemo(() => {
    const r = view === "routes" && selected ? flows?.routes.find((x) => x.room === selected) : undefined;
    if (!r) return [] as { p: Point; level: number }[];
    const pts: { p: Point; level: number }[] = [];
    for (const step of r.doors) {
      if (step.startsWith("stair:")) {
        const [, a, b] = step.split(":");
        for (const id of [a, b]) {
          const room = roomById.get(id);
          if (room) pts.push({ p: centroid(room.polygon), level: room.level });
        }
        continue;
      }
      const o = openingById.get(step);
      const w = o ? wallById.get(o.wall) : undefined;
      if (o && w) pts.push({ p: at(axis(w), o.offset), level: o.level });
    }
    const end = roomById.get(r.room);
    if (end) pts.push({ p: centroid(end.polygon), level: end.level });
    return pts;
  }, [view, selected, flows, roomById, openingById, wallById]);
  const margin = 1600;
  const text = Math.max(W, D) / 55;

  return (
    <div className="plan-sheet">
      {plan.levels.length > 1 && (
        <div className="surface-switch" role="toolbar" aria-label="Level">
          {plan.levels.map((l) => (
            <button key={l.index} className="layer" aria-pressed={l.index === lv.index} onClick={() => setLevel(l.index)}>
              {l.name}
            </button>
          ))}
        </div>
      )}
      <svg
        className="plan-svg"
        viewBox={`${-margin} ${-margin} ${W + 2 * margin} ${D + 2 * margin}`}
        role="img"
        aria-label={`${plan.name}, ${lv.name}: ${rooms.length} rooms`}
      >
        <g className="plan-rooms">
          {rooms.map((r) => (
            <polygon
              key={r.id}
              points={r.polygon.map(P).join(" ")}
              fill={marks.has(r.id) ? "var(--trace-wash)" : ROOM_FILL[r.type] ?? "#f1f2f1"}
              stroke={marks.has(r.id) ? "var(--trace)" : "none"}
              strokeWidth={marks.get(r.id) === "strong" ? text / 6 : marks.has(r.id) ? text / 14 : 0}
              strokeDasharray={marks.get(r.id) === "related" ? `${text / 3} ${text / 4}` : undefined}
              className="plan-room"
              opacity={unbuilt?.has(r.id) ? 0.35 : undefined}
              onClick={() => onSelect(selected === r.id ? null : r.id)}
            >
              <title>{`${r.name}: ${r.area_m2.toFixed(1)} m²`}</title>
            </polygon>
          ))}
        </g>
        <g className="plan-walls" fill="var(--ink)">
          {walls.flatMap((w) => {
            const a = axis(w);
            const t = w.thickness / 2;
            return solidRuns(w, byWall.get(w.id) ?? []).map(([s0, s1], i) => (
              <polygon
                key={`${w.id}-${i}`}
                className="plan-wall"
                opacity={ghost(w.id)}
                points={[at(a, s0, -t), at(a, s1, -t), at(a, s1, t), at(a, s0, t)].map(P).join(" ")}
                onClick={() => onSelect(selected === w.id ? null : w.id)}
              >
                <title>{`${w.exterior ? "Outside" : "Inside"} wall ${w.id}: ${(a.len / 1000).toFixed(2)} m`}</title>
              </polygon>
            ));
          })}
        </g>
        <g className="plan-openings" fill="none" strokeWidth={text / 10}>
          {walls.flatMap((w) =>
            (byWall.get(w.id) ?? []).map((o) => {
              const a = axis(w);
              const t = w.thickness / 2;
              const s0 = o.offset - o.width / 2;
              const s1 = o.offset + o.width / 2;
              if (o.kind === "window") {
                return (
                  <g key={o.id} stroke="var(--trace)" opacity={ghost(o.id)}>
                    {[-t, 0, t].map((v) => (
                      <line key={v} x1={at(a, s0, v)[0]} y1={D - at(a, s0, v)[1]} x2={at(a, s1, v)[0]} y2={D - at(a, s1, v)[1]} />
                    ))}
                  </g>
                );
              }
              const room = roomById.get(o.connects[0]);
              let side = 1;
              if (room) {
                const [cx, cy] = centroid(room.polygon);
                const m = at(a, o.offset);
                side = (cx - m[0]) * a.n[0] + (cy - m[1]) * a.n[1] > 0 ? 1 : -1;
              }
              const face = t * side;
              const hinge = at(a, s0, face);
              const tip = at(a, s0, face + side * o.width);
              const shut = at(a, s1, face);
              // The swing: from the open leaf's tip to the closed position, around the hinge.
              const sweep = side > 0 ? 1 : 0;
              return (
                <g key={o.id} stroke={o.kind === "entrance" ? "var(--redline)" : "var(--graphite)"} opacity={ghost(o.id)}>
                  <line x1={hinge[0]} y1={D - hinge[1]} x2={tip[0]} y2={D - tip[1]} />
                  <path d={`M ${P(tip)} A ${o.width} ${o.width} 0 0 ${sweep} ${P(shut)}`} strokeDasharray={`${text / 3} ${text / 4}`} />
                </g>
              );
            }),
          )}
        </g>
        <g className="plan-marks" pointerEvents="none">
          {[...marks].flatMap(([id, mark]) => {
            const c = component.get(id);
            const fill = "var(--trace)";
            const opacity = mark === "strong" ? 0.85 : 0.4;
            const band = (w: PlanWall, s0: number, s1: number, grow = 0) => {
              const a = axis(w);
              const t = w.thickness / 2 + grow;
              return (
                <polygon
                  key={`${id}-band`}
                  points={[at(a, s0, -t), at(a, s1, -t), at(a, s1, t), at(a, s0, t)].map(P).join(" ")}
                  fill={fill}
                  fillOpacity={opacity}
                />
              );
            };
            const wall = wallById.get(id);
            if (wall && wall.level === lv.index) {
              const ext = wall.exterior ? wall.thickness / 2 : 0;
              return [band(wall, -ext, axis(wall).len + ext)];
            }
            if (c?.kind === "wall_segment" && c.element) {
              const w = wallById.get(c.element);
              if (w && w.level === lv.index) return [band(w, Number(c.attributes.from_mm), Number(c.attributes.to_mm))];
            }
            const o = openingById.get(id);
            if (o && o.level === lv.index) {
              const w = wallById.get(o.wall);
              if (w) return [band(w, o.offset - o.width / 2, o.offset + o.width / 2, text / 5)];
            }
            if (c?.kind === "slab" && mark === "strong") {
              const outline: Point[] = plan.outline?.length
                ? plan.outline
                : [[0, 0], [W, 0], [W, D], [0, D]];
              return [
                <polygon
                  key={`${id}-slab`}
                  points={outline.map(P).join(" ")}
                  fill="none"
                  stroke="var(--trace)"
                  strokeWidth={text / 4}
                  strokeDasharray={`${text} ${text / 2}`}
                />,
              ];
            }
            return [];
          })}
        </g>
        {flows && (view === "loads" || view === "build" || memberById.has(selected ?? "")) && (
          <g className="plan-members">
            {flows.members
              .filter((m) => m.level === lv.index && (m.kind !== "lintel" || m.id === selected))
              .map((m) => {
                const on = m.id === selected;
                const sw = on ? text / 3 : text / 5;
                const pick = () => onSelect(on ? null : m.id);
                const tip = <title>{`${m.name}: ${m.reason}`}</title>;
                if (m.points.length === 1) {
                  const s = m.kind === "pad_foundation" ? Number(m.attributes.width_mm ?? text * 1.4) : text * 0.9;
                  const [x, y] = m.points[0];
                  return (
                    <rect
                      key={m.id}
                      opacity={ghost(m.id)}
                      className={`plan-member ${m.kind}`} x={x - s / 2} y={D - y - s / 2} width={s} height={s} strokeWidth={sw} onClick={pick}>
                      {tip}
                    </rect>
                  );
                }
                const [p0, p1] = m.points;
                if (m.kind === "strip_foundation") {
                  // A footing on a foundation plan: its outline, dashed, wider than the wall it carries.
                  const len = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]) || 1;
                  const h = Number(m.attributes.width_mm ?? 0) / 2;
                  const nx = (-(p1[1] - p0[1]) / len) * h;
                  const ny = ((p1[0] - p0[0]) / len) * h;
                  const corners: Point[] = [
                    [p0[0] + nx, p0[1] + ny],
                    [p1[0] + nx, p1[1] + ny],
                    [p1[0] - nx, p1[1] - ny],
                    [p0[0] - nx, p0[1] - ny],
                  ];
                  return (
                    <polygon
                      key={m.id}
                      opacity={ghost(m.id)}
                      className={`plan-member ${m.kind}`}
                      points={corners.map(P).join(" ")}
                      strokeWidth={on ? sw : sw * 0.45}
                      strokeDasharray={`${text / 2} ${text / 3}`}
                      onClick={pick}
                    >
                      {tip}
                    </polygon>
                  );
                }
                return (
                  <line
                    key={m.id}
                    opacity={ghost(m.id)}
                    className={`plan-member ${m.kind}`}
                    x1={p0[0]}
                    y1={D - p0[1]}
                    x2={p1[0]}
                    y2={D - p1[1]}
                    strokeWidth={sw}
                    onClick={pick}
                  >
                    {tip}
                  </line>
                );
              })}
          </g>
        )}
        {route.length > 0 && (
          <g className="plan-route" pointerEvents="none" strokeWidth={text / 5} fill="var(--redline)">
            {route.slice(1).map((q, k) => {
              const p = route[k];
              if (p.level !== lv.index || q.level !== lv.index) return null;
              return <line key={k} x1={p.p[0]} y1={D - p.p[1]} x2={q.p[0]} y2={D - q.p[1]} stroke="var(--redline)" />;
            })}
            {route
              .filter((q) => q.level === lv.index)
              .map((q, k) => (
                <circle key={k} cx={q.p[0]} cy={D - q.p[1]} r={text / 3} />
              ))}
          </g>
        )}
        <g className="plan-labels" fontSize={text} textAnchor="middle">
          {rooms.map((r) => {
            const [cx, cy] = centroid(r.polygon);
            return (
              <text key={r.id} x={cx} y={D - cy} className="plan-label" pointerEvents="none">
                <tspan x={cx} dy={-text * 0.2}>
                  {r.name}
                </tspan>
                <tspan x={cx} dy={text * 1.2} className="plan-area">
                  {r.area_m2.toFixed(1)} m²
                </tspan>
              </text>
            );
          })}
        </g>
        <g className="plan-dims" stroke="var(--graphite)" strokeWidth={text / 14} fontSize={text * 0.9} textAnchor="middle">
          <line x1={0} y1={D + margin * 0.55} x2={W} y2={D + margin * 0.55} />
          <line x1={0} y1={D + margin * 0.4} x2={0} y2={D + margin * 0.7} />
          <line x1={W} y1={D + margin * 0.4} x2={W} y2={D + margin * 0.7} />
          <text x={W / 2} y={D + margin * 0.5} stroke="none" fill="var(--ink)">
            {(W / 1000).toFixed(2)} m
          </text>
          <line x1={-margin * 0.55} y1={0} x2={-margin * 0.55} y2={D} />
          <line x1={-margin * 0.7} y1={0} x2={-margin * 0.4} y2={0} />
          <line x1={-margin * 0.7} y1={D} x2={-margin * 0.4} y2={D} />
          <text x={-margin * 0.65} y={D / 2} stroke="none" fill="var(--ink)" transform={`rotate(-90 ${-margin * 0.65} ${D / 2})`}>
            {(D / 1000).toFixed(2)} m
          </text>
          <text x={W + margin * 0.5} y={-margin * 0.35} stroke="none" fill="var(--graphite)" fontSize={text * 1.1}>
            N ↑
          </text>
        </g>
      </svg>
      {titleBlock}
    </div>
  );
}
