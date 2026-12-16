import { useEffect, useMemo, useState } from "react";
import type { BuildSequence, BuildingComponent, DesignIntent, DomainKnowledge, BuildingFlows, BuildingGraph, BuildingLink, ComponentKind, Relation } from "../types";
import { BuildSection, BuildView } from "./BuildView";
import { IntentSection, IntentView } from "./IntentView";
import { RulesSection, RulesView } from "./RulesView";
import { FlowSections, LoadsView, MemberCard, RoutesView, ViewSwitch, type PartsView } from "./FlowsViews";

// Components (stage D1, OD-84): the plan as a building graph. The tree shows what each component is part of
// (building, levels, walls with their solid parts and openings, rooms, slabs); the card under it shows the
// selected component's sizes, its links in plain words and where it came from. Every name in the card is a
// button that selects that component, so the links can be followed across the plan. With the plan's flows
// (stage D2, OD-85) two more views sit beside the tree, Loads and Routes, and the card adds the part's load,
// its route from the entrance and what a change to it reaches.

type Props = {
  graph: BuildingGraph | null;
  flows?: BuildingFlows | null;
  sequence?: BuildSequence | null;
  intent?: DesignIntent | null;
  knowledge?: DomainKnowledge | null;
  buildDay?: number;
  onBuildDay?: (d: number) => void;
  view?: PartsView;
  onView?: (v: PartsView) => void;
  selected: string | null;
  onSelect: (id: string | null) => void;
};

const PLURAL: Record<ComponentKind, string> = {
  building: "buildings",
  outside: "outsides",
  level: "levels",
  room: "rooms",
  wall: "walls",
  wall_segment: "solid wall parts",
  opening: "openings",
  slab: "slabs",
};

const KIND: Record<ComponentKind, string> = {
  building: "Building",
  outside: "Outside",
  level: "Level",
  room: "Room",
  wall: "Wall",
  wall_segment: "Solid part of a wall",
  opening: "Opening",
  slab: "Slab",
};

// How a link reads from each end: [from the source, from the target].
const PHRASE: Record<Relation, [string, string]> = {
  contains: ["Contains", "Part of"],
  bounds: ["Bounds", "Bounded by"],
  hosts: ["Hosts", "In wall"],
  connects: ["Connects", "Reached through"],
  lights: ["Lights", "Lit by"],
  adjoins: ["Next to", "Next to"],
  opens_to: ["Open to", "Open to"],
  joins: ["Meets", "Meets"],
  rests_on: ["Sits on", "Under"],
  covers: ["Covers", "Covered by"],
  rises_to: ["Stair rises to", "Stair comes up from"],
};

// The tree lists children in this order of kind.
const ORDER: ComponentKind[] = ["level", "room", "wall", "wall_segment", "opening", "slab", "outside"];

const ATTR: Record<string, [string, (v: unknown) => string]> = {
  type: ["Type", (v) => String(v)],
  area_m2: ["Area", (v) => `${Number(v).toFixed(1)} m²`],
  target_area_m2: ["Asked for", (v) => `${Number(v).toFixed(1)} m²`],
  length_mm: ["Length", (v) => `${(Number(v) / 1000).toFixed(2)} m`],
  thickness_mm: ["Thickness", (v) => `${Number(v).toFixed(0)} mm`],
  height_mm: ["Height", (v) => `${(Number(v) / 1000).toFixed(2)} m`],
  width_mm: ["Width", (v) => `${(Number(v) / 1000).toFixed(2)} m`],
  sill_mm: ["Sill", (v) => `${Number(v).toFixed(0)} mm`],
  exterior: ["Outside wall", (v) => (v ? "yes" : "no")],
  elevation_mm: ["Floor level", (v) => `${(Number(v) / 1000).toFixed(2)} m`],
  top_mm: ["Top", (v) => `${(Number(v) / 1000).toFixed(2)} m`],
  gross_area_m2: ["Gross area", (v) => `${Number(v).toFixed(1)} m²`],
  levels: ["Levels", (v) => String(v)],
  from_mm: ["From", (v) => `${(Number(v) / 1000).toFixed(2)} m along the wall`],
  to_mm: ["To", (v) => `${(Number(v) / 1000).toFixed(2)} m`],
};

function sortKey(c: BuildingComponent): string {
  const k = ORDER.indexOf(c.kind);
  // ids end in a number (L0.R3, L0.W12): pad it so 12 sorts after 3
  return `${k < 0 ? 9 : k}-${c.id.replace(/\d+/g, (d) => d.padStart(4, "0"))}`;
}

export function ComponentsPanel({ graph, flows, sequence, intent, knowledge, buildDay = 0, onBuildDay, view = "parts", onView, selected, onSelect }: Props) {
  const byId = useMemo(() => new Map((graph?.components ?? []).map((c) => [c.id, c])), [graph]);
  const members = useMemo(() => new Map((flows?.members ?? []).map((m) => [m.id, m])), [flows]);
  // A name used on more than one level (each floor's "Stair" or "Hall") is given with its level.
  const repeated = useMemo(() => {
    const levels = new Map<string, Set<number>>();
    for (const c of graph?.components ?? [])
      if (c.level !== null) levels.set(c.name, new Set([...(levels.get(c.name) ?? []), c.level]));
    return new Set([...levels].filter(([, l]) => l.size > 1).map(([n]) => n));
  }, [graph]);
  const name = (id: string) => {
    const c = byId.get(id);
    if (c && c.level !== null && repeated.has(c.name)) return `${c.name}, ${byId.get(`L${c.level}`)?.name ?? `level ${c.level}`}`;
    return c?.name ?? members.get(id)?.name ?? id;
  };
  const pick = (id: string) => onSelect(id);
  const children = useMemo(() => {
    const m = new Map<string, BuildingComponent[]>();
    for (const c of graph?.components ?? []) if (c.parent) m.set(c.parent, [...(m.get(c.parent) ?? []), c]);
    for (const list of m.values()) list.sort((a, b) => sortKey(a).localeCompare(sortKey(b)));
    return m;
  }, [graph]);
  const [open, setOpen] = useState<Set<string>>(() => new Set(["building"]));
  // Selecting a component (here, on the plan or in the room schedule) opens the branches that lead to it.
  useEffect(() => {
    if (!selected) return;
    const up = new Set<string>();
    for (let c = byId.get(selected); c?.parent; c = byId.get(c.parent)) up.add(c.parent);
    if ([...up].some((id) => !open.has(id))) setOpen((prev) => new Set([...prev, ...up]));
    document.getElementById(`component-${selected}`)?.scrollIntoView({ block: "nearest" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected, byId]);

  if (!graph) return <p className="quiet">The component graph appears once the plan is laid out or read.</p>;
  const root = byId.get("building");
  const counts = new Map<ComponentKind, number>();
  for (const c of graph.components) counts.set(c.kind, (counts.get(c.kind) ?? 0) + 1);

  const toggle = (id: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const node = (c: BuildingComponent, depth: number): React.ReactNode => {
    const kids = children.get(c.id) ?? [];
    const isOpen = open.has(c.id);
    return (
      <li key={c.id} role="treeitem" aria-expanded={kids.length ? isOpen : undefined} aria-selected={selected === c.id}>
        <div className={`component-row ${selected === c.id ? "on" : ""}`} style={{ paddingLeft: `${depth * 14}px` }}>
          {kids.length ? (
            <button className="component-twist" aria-label={isOpen ? `Close ${c.name}` : `Open ${c.name}`} onClick={() => toggle(c.id)}>
              {isOpen ? "▾" : "▸"}
            </button>
          ) : (
            <span className="component-twist" aria-hidden="true" />
          )}
          <button id={`component-${c.id}`} className="component-name" onClick={() => onSelect(selected === c.id ? null : c.id)}>
            {c.name}
            {kids.length > 0 && <span className="quiet small"> {kids.length}</span>}
          </button>
        </div>
        {kids.length > 0 && isOpen && <ul role="group">{kids.map((k) => node(k, depth + 1))}</ul>}
      </li>
    );
  };

  const shown =
    view === "build" ? (sequence ? view : "parts") : view === "intent" ? (intent ? view : "parts") : view === "rules" ? (knowledge ? view : "parts") : flows ? view : "parts";
  const member = selected ? members.get(selected) : undefined;
  const card =
    selected && byId.get(selected) ? (
      <ComponentCard
        c={byId.get(selected)!}
        graph={graph}
        byId={byId}
        onSelect={onSelect}
        flows={flows ?? null}
        sequence={sequence ?? null}
        intent={intent ?? null}
        knowledge={knowledge ?? null}
        name={name}
      />
    ) : member && flows ? (
      <MemberCard m={member} flows={flows} name={name} onSelect={pick}>
        {sequence && <BuildSection part={member.id} seq={sequence} name={name} onSelect={pick} />}
        {intent && <IntentSection part={member.id} di={intent} />}
        {knowledge && <RulesSection part={member.id} dk={knowledge} />}
      </MemberCard>
    ) : null;

  return (
    <div className="components-panel">
      <h2>Components</h2>
      {onView && <ViewSwitch view={shown} onView={onView} hasFlows={!!flows} hasSequence={!!sequence} hasIntent={!!intent} hasRules={!!knowledge} />}
      {shown === "loads" && flows && <LoadsView flows={flows} name={name} selected={selected} onSelect={pick} />}
      {shown === "routes" && flows && <RoutesView flows={flows} name={name} selected={selected} onSelect={pick} />}
      {shown === "build" && sequence && (
        <BuildView seq={sequence} name={name} selected={selected} onSelect={pick} buildDay={buildDay} onBuildDay={onBuildDay ?? (() => {})} />
      )}
      {shown === "intent" && intent && <IntentView di={intent} onSelect={pick} />}
      {shown === "rules" && knowledge && <RulesView dk={knowledge} name={name} onSelect={pick} />}
      {shown !== "parts" && card}
      {shown === "parts" && (
        <>
      <p className="quiet">
        {(["level", "room", "wall", "wall_segment", "opening", "slab"] as ComponentKind[])
          .filter((k) => counts.get(k))
          .map((k) => `${counts.get(k)} ${counts.get(k) === 1 ? KIND[k].toLowerCase() : PLURAL[k]}`)
          .join(", ")}
        ; {graph.links.filter((l) => l.relation !== "contains").length} links between them.
      </p>
      {graph.issues.length > 0 && (
        <div className="flag severity-review" role="status">
          <strong>{graph.issues.length} found in the plan</strong>
          <ul>
            {graph.issues.map((i, n) => (
              <li key={n}>
                <button className="link" onClick={() => onSelect(i.component)}>
                  {i.component}
                </button>
                : {i.message}
              </li>
            ))}
          </ul>
        </div>
      )}
      <ul className="component-tree" role="tree" aria-label="Components of the building">
        {root && node(root, 0)}
      </ul>
      {card}
        </>
      )}
    </div>
  );
}

function ComponentCard({
  c,
  graph,
  byId,
  onSelect,
  flows,
  sequence,
  intent,
  knowledge,
  name,
}: {
  c: BuildingComponent;
  graph: BuildingGraph;
  byId: Map<string, BuildingComponent>;
  onSelect: (id: string) => void;
  flows: BuildingFlows | null;
  sequence: BuildSequence | null;
  intent: DesignIntent | null;
  knowledge: DomainKnowledge | null;
  name: (id: string) => string;
}) {
  // Group the links by how they read from this component; "contains" shows as the parent and the tree.
  const groups = new Map<string, { id: string; note?: string }[]>();
  const add = (label: string, id: string, l: BuildingLink) => {
    const kind = l.attributes.kind ? String(l.attributes.kind) : undefined;
    const walls = Array.isArray(l.attributes.walls) ? `across ${(l.attributes.walls as string[]).join(", ")}` : undefined;
    groups.set(label, [...(groups.get(label) ?? []), { id, note: kind ?? walls }]);
  };
  for (const l of graph.links) {
    if (l.relation === "contains") continue;
    if (l.source === c.id) add(PHRASE[l.relation][0], l.target, l);
    else if (l.target === c.id) add(PHRASE[l.relation][1], l.source, l);
  }
  // Where it came from: drawing entities, rows of the brief, and the pack settings that sized it.
  const from = { drawing: new Set<string>(), brief: new Set<string>(), settings: new Set<string>() };
  for (const s of c.sources) {
    for (const h of s.handle ? s.handle.split(",") : []) {
      if (h.startsWith("settings.")) from.settings.add(h.slice("settings.".length));
      else if (s.layer) from.drawing.add(h);
      else from.brief.add(h);
    }
  }
  const list = (v: Set<string>) => [...v].slice(0, 8).join(", ") + (v.size > 8 ? ` and ${v.size - 8} more` : "");
  const origin = [
    from.drawing.size ? `drawing entities ${list(from.drawing)}` : "",
    from.brief.size ? `the brief (${list(from.brief)})` : "",
    from.settings.size ? `pack settings ${list(from.settings)}` : "",
  ].filter(Boolean);
  const attrs = Object.entries(c.attributes).filter(([k]) => k in ATTR);
  const parent = c.parent ? byId.get(c.parent) : undefined;
  return (
    <section className="component-card" aria-label={`${c.name} in detail`}>
      <h3>{c.name}</h3>
      <p className="quiet small">
        {KIND[c.kind]}
        {c.kind === "opening" && c.attributes.kind ? `, ${String(c.attributes.kind)}` : ""}
        {parent && (
          <>
            {" "}
            · part of{" "}
            <button className="link" onClick={() => onSelect(parent.id)}>
              {parent.name}
            </button>
          </>
        )}
      </p>
      {attrs.length > 0 && (
        <dl className="component-attrs">
          {attrs.map(([k, v]) => (
            <div key={k}>
              <dt>{ATTR[k][0]}</dt>
              <dd>{ATTR[k][1](v)}</dd>
            </div>
          ))}
        </dl>
      )}
      {groups.size > 0 ? (
        <dl className="component-links">
          {[...groups].map(([label, items]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>
                {items.map((it, n) => (
                  <span key={`${it.id}-${n}`}>
                    {n > 0 && ", "}
                    <button className="link" onClick={() => onSelect(it.id)}>
                      {byId.get(it.id)?.name ?? it.id}
                    </button>
                    {(() => {
                      // A component on another level is named with its level (two stairs are both "Stair").
                      const other = byId.get(it.id);
                      const lv = other?.level;
                      if (lv === null || lv === undefined || c.level === null || lv === c.level) return null;
                      return <span className="quiet small"> ({byId.get(`L${lv}`)?.name ?? `level ${lv}`})</span>;
                    })()}
                    {it.note && <span className="quiet small"> ({it.note})</span>}
                  </span>
                ))}
              </dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className="quiet small">No links to other components.</p>
      )}
      {flows && <FlowSections id={c.id} flows={flows} name={name} onSelect={onSelect} />}
      {sequence && <BuildSection part={c.id} seq={sequence} name={name} onSelect={onSelect} />}
      {intent && <IntentSection part={c.id} di={intent} />}
      {knowledge && <RulesSection part={c.id} dk={knowledge} />}
      <p className="quiet small">
        {origin.length > 0 ? `From ${origin.join("; ")}.` : "Made by the graph, not drawn."}
      </p>
    </section>
  );
}
