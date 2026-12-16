import { useState } from "react";
import type { BuildingFlows, DependencyKind, FlowMember, MemberKind } from "../types";

// Stage D2 (OD-85): what flows through the plan. The Components tab shows these as two more views beside the
// parts tree (Loads, Routes) and as sections of the selected part's card: its load and where the load goes,
// its route from the entrance, and what a change to it reaches. Every name is a button that selects it.

export type PartsView = "parts" | "loads" | "routes" | "build" | "intent" | "rules";

type Pick = (id: string) => void;
type Name = (id: string) => string;

export const MEMBER_KIND: Record<MemberKind, [string, string]> = {
  beam: ["Beam", "beams"],
  column: ["Column", "columns"],
  strip_foundation: ["Strip foundation", "strip foundations"],
  pad_foundation: ["Pad foundation", "pad foundations"],
  lintel: ["Lintel", "lintels"],
};

const DEP_KIND: Record<DependencyKind, string> = {
  geometry: "shape",
  load: "load",
  support: "support",
  circulation: "routes",
  daylight: "daylight",
};

export const kN = (v: number) => `${v >= 100 ? v.toFixed(0) : v.toFixed(1)} kN`;

function Who({ id, name, onSelect }: { id: string; name: Name; onSelect: Pick }) {
  return (
    <button className="link" onClick={() => onSelect(id)}>
      {name(id)}
    </button>
  );
}

function stepName(step: string, name: Name): string {
  if (!step.startsWith("stair:")) return name(step);
  const [, from, to] = step.split(":");
  return `stair ${name(from)} → ${name(to)}`;
}

export function ViewSwitch({
  view,
  onView,
  hasFlows,
  hasSequence,
  hasIntent = false,
  hasRules = false,
}: {
  view: PartsView;
  onView: (v: PartsView) => void;
  hasFlows: boolean;
  hasSequence: boolean;
  hasIntent?: boolean;
  hasRules?: boolean;
}) {
  const views: [PartsView, string][] = [
    ["parts", "Parts"],
    ["loads", "Loads"],
    ["routes", "Routes"],
    ["build", "Build"],
    ["intent", "Intent"],
    ["rules", "Rules"],
  ];
  const off = (v: PartsView) =>
    v === "loads" || v === "routes" ? !hasFlows : v === "build" ? !hasSequence : v === "intent" ? !hasIntent : v === "rules" ? !hasRules : false;
  return (
    <div className="surface-switch parts-views" role="toolbar" aria-label="What to show">
      {views.map(([v, label]) => (
        <button key={v} className="layer" aria-pressed={view === v} disabled={off(v)} onClick={() => onView(v)}>
          {label}
        </button>
      ))}
    </div>
  );
}

export function LoadsView({ flows, name, selected, onSelect }: { flows: BuildingFlows; name: Name; selected: string | null; onSelect: Pick }) {
  const b = flows.balance;
  const byKind = new Map<MemberKind, FlowMember[]>();
  for (const m of flows.members) byKind.set(m.kind, [...(byKind.get(m.kind) ?? []), m]);
  const walls = flows.loads
    .filter((l) => l.kN_per_m !== null && !l.component.startsWith("F.") && !/^B\d/.test(l.component))
    .sort((p, q) => (q.kN_per_m ?? 0) - (p.kN_per_m ?? 0));
  const issues = flows.issues.filter((i) => i.code === "WALL_ON_BEAM" || i.code === "COLUMN_INFERRED" || i.code === "LOAD_IMBALANCE");
  const [showLintels, setShowLintels] = useState(false);
  return (
    <div className="flows-view">
      <p>
        {kN(b.applied_kN)} from walls, floors and roof reaches the foundations as {kN(b.foundations_kN)}
        {Math.abs(b.difference_kN) < 0.01 ? " (in balance)" : `, ${kN(Math.abs(b.difference_kN))} adrift`}. The ground slab puts{" "}
        {kN(b.ground_slab_kN)} straight on the ground.
      </p>
      {issues.length > 0 && <IssueBox issues={issues} name={name} onSelect={onSelect} title="Where the load path needed help" />}
      <h3>Inferred members</h3>
      <p className="quiet small">Not drawn on the plan; added so every load has a way down.</p>
      <dl className="component-links">
        {(["beam", "column", "pad_foundation", "strip_foundation", "lintel"] as MemberKind[])
          .filter((k) => byKind.get(k)?.length)
          .map((k) => {
            const list = byKind.get(k)!;
            const hide = k === "lintel" && !showLintels;
            return (
              <div key={k}>
                <dt>
                  {list.length} {list.length === 1 ? MEMBER_KIND[k][0].toLowerCase() : MEMBER_KIND[k][1]}
                </dt>
                <dd>
                  {hide ? (
                    <button className="link" onClick={() => setShowLintels(true)}>
                      one over every opening; show them
                    </button>
                  ) : (
                    list.map((m, n) => (
                      <span key={m.id} className={selected === m.id ? "on" : undefined}>
                        {n > 0 && ", "}
                        <button className="link" onClick={() => onSelect(m.id)} title={m.name}>
                          {/* a footing or lintel is listed by the wall or opening it serves */}
                          {(k === "strip_foundation" || k === "lintel") && m.host ? m.host : m.id}
                        </button>
                        {m.attributes.load_kN !== undefined && <span className="quiet small"> {kN(Number(m.attributes.load_kN))}</span>}
                      </span>
                    ))
                  )}
                </dd>
              </div>
            );
          })}
      </dl>
      <h3>Walls by load</h3>
      <table className="flows-table">
        <thead>
          <tr>
            <th scope="col">Wall</th>
            <th scope="col">Own</th>
            <th scope="col">Carried</th>
            <th scope="col">Per metre</th>
          </tr>
        </thead>
        <tbody>
          {walls.map((l) => (
            <tr key={l.component} className={selected === l.component ? "on" : undefined}>
              <td>
                <Who id={l.component} name={name} onSelect={onSelect} />
              </td>
              <td>{kN(l.own_kN)}</td>
              <td>{kN(l.received_kN)}</td>
              <td>{(l.kN_per_m ?? 0).toFixed(1)} kN/m</td>
            </tr>
          ))}
        </tbody>
      </table>
      <Assumptions flows={flows} />
    </div>
  );
}

export function RoutesView({ flows, name, selected, onSelect }: { flows: BuildingFlows; name: Name; selected: string | null; onSelect: Pick }) {
  const routes = [...flows.routes].sort((p, q) => p.distance_m - q.distance_m);
  const doors = Object.entries(flows.door_use).sort((p, q) => q[1] - p[1]);
  const issues = flows.issues.filter((i) => i.code.startsWith("ROUTE") || i.code === "ROOM_UNREACHABLE");
  return (
    <div className="flows-view">
      <p className="quiet">
        Walking routes from the entrance, door to door, shortest first. Pick a room to see its route on the plan.
      </p>
      {issues.length > 0 && <IssueBox issues={issues} name={name} onSelect={onSelect} title="Routes to look at" />}
      <table className="flows-table">
        <thead>
          <tr>
            <th scope="col">Room</th>
            <th scope="col">Distance</th>
            <th scope="col">Through</th>
          </tr>
        </thead>
        <tbody>
          {routes.map((r) => (
            <tr key={r.room} className={selected === r.room ? "on" : undefined}>
              <td>
                <Who id={r.room} name={name} onSelect={onSelect} />
              </td>
              <td>{r.distance_m.toFixed(1)} m</td>
              <td className="small">
                {r.spaces.slice(1, -1).map((s) => name(s)).join(" → ") || "straight in"}
                {r.through_private.length > 0 && <span className="flag-word"> private</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {doors.length > 0 && (
        <>
          <h3>Busiest doors</h3>
          <p className="small">
            {doors.slice(0, 6).map(([d, n], k) => (
              <span key={d}>
                {k > 0 && ", "}
                <Who id={d} name={name} onSelect={onSelect} /> <span className="quiet">({n} {n === 1 ? "route" : "routes"})</span>
              </span>
            ))}
          </p>
        </>
      )}
    </div>
  );
}

function IssueBox({ issues, name, onSelect, title }: { issues: BuildingFlows["issues"]; name: Name; onSelect: Pick; title: string }) {
  return (
    <div className="flag severity-info" role="status">
      <strong>{title}</strong>
      <ul>
        {issues.map((i, n) => (
          <li key={n}>
            <Who id={i.component} name={name} onSelect={onSelect} />: {i.message}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Assumptions({ flows }: { flows: BuildingFlows }) {
  return (
    <details className="small">
      <summary>What this load path assumes</summary>
      <ul>
        {flows.assumptions.map((a) => (
          <li key={a}>{a}</li>
        ))}
        <li>Every setting is illustrative: no building code has been chosen for floor plans (OD-80).</li>
      </ul>
    </details>
  );
}

// The flow sections of a part's card: its load, its route, and what a change to it reaches.
export function FlowSections({ id, flows, name, onSelect }: { id: string; flows: BuildingFlows; name: Name; onSelect: Pick }) {
  const load = flows.loads.find((l) => l.component === id);
  const out = flows.transfers.filter((t) => t.source === id);
  const into = flows.transfers.filter((t) => t.target === id);
  const route = flows.routes.find((r) => r.room === id);
  const reach = flows.impact[id] ?? [];
  const deps = flows.dependencies.filter((d) => d.source === id);
  const kinds = [...new Set(deps.map((d) => d.kind))];
  const [open, setOpen] = useState(false);
  // Transfers from one part to another can come in several pieces (one per panel edge): add them up.
  const sum = (list: typeof out, key: "source" | "target") => {
    const m = new Map<string, number>();
    for (const t of list) m.set(t[key], (m.get(t[key]) ?? 0) + t.load_kN);
    return [...m];
  };
  return (
    <>
      {load && (
        <dl className="component-links">
          <div>
            <dt>Load</dt>
            <dd>
              {load.own_kN > 0 && `${kN(load.own_kN)} own`}
              {load.own_kN > 0 && load.received_kN > 0 && " + "}
              {load.received_kN > 0 && `${kN(load.received_kN)} carried`} = <strong>{kN(load.total_kN)}</strong>
              {load.kN_per_m !== null && <span className="quiet small"> ({load.kN_per_m.toFixed(1)} kN/m)</span>}
            </dd>
          </div>
          {into.length > 0 && (
            <div>
              <dt>Carries</dt>
              <dd>
                {sum(into, "source").map(([s, v], n) => (
                  <span key={s}>
                    {n > 0 && ", "}
                    <Who id={s} name={name} onSelect={onSelect} /> <span className="quiet small">{kN(v)}</span>
                  </span>
                ))}
              </dd>
            </div>
          )}
          {out.length > 0 && (
            <div>
              <dt>Passes it to</dt>
              <dd>
                {sum(out, "target").map(([t, v], n) => (
                  <span key={t}>
                    {n > 0 && ", "}
                    <Who id={t} name={name} onSelect={onSelect} /> <span className="quiet small">{kN(v)}</span>
                  </span>
                ))}
              </dd>
            </div>
          )}
        </dl>
      )}
      {route && (
        <dl className="component-links">
          <div>
            <dt>From the entrance</dt>
            <dd>
              {route.distance_m.toFixed(1)} m through {route.doors.map((d) => stepName(d, name)).join(", ")}
              {route.through_private.length > 0 && (
                <span className="flag-word"> passes through {route.through_private.map(name).join(", ")}</span>
              )}
            </dd>
          </div>
        </dl>
      )}
      {reach.length > 0 && (
        <div className="impact">
          <button className="link" aria-expanded={open} onClick={() => setOpen(!open)}>
            A change here reaches {reach.length} {reach.length === 1 ? "part" : "parts"}
          </button>
          <span className="quiet small"> ({kinds.map((k) => DEP_KIND[k]).join(", ")})</span>
          {open && (
            <p className="small">
              {reach.map((r, n) => (
                <span key={r}>
                  {n > 0 && ", "}
                  <Who id={r} name={name} onSelect={onSelect} />
                </span>
              ))}
            </p>
          )}
        </div>
      )}
    </>
  );
}

export function MemberCard({
  m,
  flows,
  name,
  onSelect,
  children,
}: {
  m: FlowMember;
  flows: BuildingFlows;
  name: Name;
  onSelect: Pick;
  children?: React.ReactNode;
}) {
  const len = m.attributes.length_mm;
  return (
    <section className="component-card member-card" aria-label={`${m.name} in detail`}>
      <h3>{m.name}</h3>
      <p className="quiet small">
        {MEMBER_KIND[m.kind][0]}, inferred
        {m.host && (
          <>
            {" "}
            · for <Who id={m.host} name={name} onSelect={onSelect} />
          </>
        )}
      </p>
      <p className="small">{m.reason[0].toUpperCase() + m.reason.slice(1)}.</p>
      {len !== undefined && (
        <dl className="component-attrs">
          <div>
            <dt>Length</dt>
            <dd>{(Number(len) / 1000).toFixed(2)} m</dd>
          </div>
          {m.attributes.bearing_mm !== undefined && (
            <div>
              <dt>Bearing each end</dt>
              <dd>{Number(m.attributes.bearing_mm).toFixed(0)} mm</dd>
            </div>
          )}
          {m.kind === "lintel" && m.attributes.load_kN !== undefined && (
            <div>
              <dt>Wall over it</dt>
              <dd>{kN(Number(m.attributes.load_kN))}</dd>
            </div>
          )}
        </dl>
      )}
      <FlowSections id={m.id} flows={flows} name={name} onSelect={onSelect} />
      {children}
    </section>
  );
}
