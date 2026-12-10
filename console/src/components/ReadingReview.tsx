import { useEffect, useMemo, useState } from "react";
import { formatValue } from "../geometry";
import type { DesignGraph, DesignNode, FeatureEdit, Geometry, RunView } from "../types";
import type { Selection } from "./Inspector";

// Deck SD-2 (slide 70): the person confirms what was read before a model is built. A correction is
// sent with the approval and becomes a reviewed design graph; the drawing itself is never changed
// (edp_kit.readings on the server).

const LOW = 0.9; // edp_kit.readings.LOW_CONFIDENCE

const SOURCE_TEXT: Record<string, string> = {
  geometric: "measured by a dimension",
  by_value: "matched to a dimension by value",
  geometry_only: "from geometry, no dimension",
  part_level: "overall dimension",
};

type Reading = { node: DesignNode; label: string; confidence: number; group: string };

// Feature types a reviewer can add or change to, and the values each needs (edp_kit.readings.FEATURE_VALUES).
const FEATURE_VALUES: Record<string, string[]> = { hole: ["diameter", "x", "y"], slot: ["length", "width"] };
const POSITIONS = new Set(["x", "y"]);

type Choice = { action: "keep" } | { action: "remove" } | { action: "retype"; type: string; values: Record<string, string> };
type Added = { type: string; values: Record<string, string>; handles: string[] };

type Props = {
  graph: DesignGraph;
  geometry: Geometry | null;
  view: RunView;
  selection: Selection;
  onSelect: (s: Selection) => void;
  onReview: (
    decision: "approve" | "reject",
    reviewer: string,
    corrections?: Record<string, number>,
    features?: FeatureEdit[],
  ) => void;
  pick: string[] | null;
  onPickChange: (pick: string[] | null) => void;
};

/** Values typed for a feature, as numbers, or null if one is missing or not a valid size. */
function numbers(type: string, raw: Record<string, string>): Record<string, number> | null {
  const out: Record<string, number> = {};
  for (const name of FEATURE_VALUES[type] ?? []) {
    const v = Number(raw[name]);
    if (raw[name] === undefined || raw[name].trim() === "" || !Number.isFinite(v) || v < 0 || (v === 0 && !POSITIONS.has(name))) return null;
    out[name] = v;
  }
  if (type === "slot" && out.length <= out.width) return null;
  return out;
}

const round = (v: number) => String(Math.round(v * 1000) / 1000);

/** Values suggested from the picked entities: a circle gives a hole, two equal half-arcs a slot.
 * A hole's position is measured from the datum corner that an existing hole's reading implies. */
function suggest(type: string, handles: string[], geometry: Geometry | null, graph: DesignGraph): Record<string, string> {
  const byHandle = new Map((geometry?.entities ?? []).filter((e) => e.locator.handle).map((e) => [e.locator.handle as string, e]));
  const picked = handles.map((h) => byHandle.get(h)).filter((e) => !!e);
  if (type === "hole") {
    const c = picked.find((e) => e.kind === "circle");
    if (!c) return {};
    const [cx, cy] = c.data.center as number[];
    const out: Record<string, string> = { diameter: round(2 * c.data.radius) };
    const nodes = new Map(graph.nodes.map((n) => [n.id, n]));
    for (const f of graph.nodes) {
      if (f.kind !== "feature" || f.feature_type !== "hole" || f.attributes.removed) continue;
      const circle = f.sources.map((s) => (s.handle ? byHandle.get(s.handle) : undefined)).find((e) => e?.kind === "circle");
      const x = nodes.get(`${f.id}.x`)?.attributes.value;
      const y = nodes.get(`${f.id}.y`)?.attributes.value;
      if (!circle || typeof x !== "number" || typeof y !== "number") continue;
      const [fx, fy] = circle.data.center as number[];
      out.x = round(cx - (fx - x));
      out.y = round(cy - (fy - y));
      break;
    }
    return out;
  }
  const arcs = picked.filter((e) => e.kind === "arc");
  if (type === "slot" && arcs.length === 2 && Math.abs(arcs[0].data.radius - arcs[1].data.radius) < 1e-6) {
    const [ax, ay] = arcs[0].data.center as number[];
    const [bx, by] = arcs[1].data.center as number[];
    const r = arcs[0].data.radius as number;
    return { length: round(Math.hypot(bx - ax, by - ay) + 2 * r), width: round(2 * r) };
  }
  return {};
}

function ValueInputs({
  type,
  values,
  onChange,
  label,
}: {
  type: string;
  values: Record<string, string>;
  onChange: (v: Record<string, string>) => void;
  label: string;
}) {
  return (
    <span className="feature-values">
      {(FEATURE_VALUES[type] ?? []).map((name) => (
        <label key={name}>
          {name}
          <input
            type="number"
            inputMode="decimal"
            step="any"
            min="0"
            aria-label={`${label} ${name}`}
            value={values[name] ?? ""}
            onChange={(e) => onChange({ ...values, [name]: e.target.value })}
          />
        </label>
      ))}
      {type === "slot" && <span className="quiet small">The plate template cuts one slot, at the centre of the plate.</span>}
    </span>
  );
}

function handlesOf(node: DesignNode): Set<string> {
  return new Set(node.sources.map((s) => s.handle).filter((h): h is string => !!h));
}

function readingsOf(graph: DesignGraph): Reading[] {
  const owner = new Map(graph.edges.filter((e) => e.relation === "has_parameter").map((e) => [e.target, e.source]));
  return graph.nodes
    .filter((n) => n.kind === "parameter" && (owner.has(n.id) || n.attributes.role))
    .map((n) => {
      const feature = owner.get(n.id);
      return {
        node: n,
        label: feature ? `${feature} ${n.attributes.name}` : `plate ${n.attributes.role}`,
        confidence: typeof n.attributes.confidence === "number" ? n.attributes.confidence : 1,
        group: feature ?? "part",
      };
    });
}

export function ReadingReview({ graph, geometry, view, selection, onSelect, onReview, pick, onPickChange }: Props) {
  const [reviewer, setReviewer] = useState("");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [choices, setChoices] = useState<Record<string, Choice>>({});
  const [added, setAdded] = useState<Added[]>([]);
  const [draft, setDraft] = useState<{ type: string; values: Record<string, string> } | null>(null);
  const readings = useMemo(() => readingsOf(graph), [graph]);
  const features = useMemo(() => graph.nodes.filter((n) => n.kind === "feature" && !n.attributes.removed), [graph]);
  const gone = new Set(Object.entries(choices).filter(([, c]) => c.action !== "keep").map(([id]) => id));
  const stop = view.status.results.at(-1);
  const metric = stop ? (Object.values(stop.metrics ?? {})[0] as { confidence?: Record<string, { min: number; mean: number }> } | undefined) : undefined;
  const byFeature = Object.entries(metric?.confidence ?? {});
  const low = readings.filter((r) => r.confidence < LOW).length;

  const corrections: Record<string, number> = {};
  let invalid = 0;
  for (const r of readings) {
    if (gone.has(r.group)) continue; // the feature is removed or changed below
    const raw = edits[r.node.id];
    if (raw === undefined || raw.trim() === "") continue;
    const v = Number(raw);
    if (!Number.isFinite(v) || v <= 0) invalid += 1;
    else if (v !== r.node.attributes.value) corrections[r.node.id] = v;
  }
  const featureEdits: FeatureEdit[] = [];
  for (const [id, c] of Object.entries(choices)) {
    if (c.action === "remove") featureEdits.push({ action: "remove", id });
    else if (c.action === "retype") {
      const values = numbers(c.type, c.values);
      if (values) featureEdits.push({ action: "retype", id, type: c.type, values });
      else invalid += 1;
    }
  }
  for (const a of added) featureEdits.push({ action: "add", type: a.type, values: numbers(a.type, a.values)!, handles: a.handles });
  const changed = Object.keys(corrections).length + featureEdits.length;
  const builds = !!view.domain_pack; // without a domain pack (an upload) blocks 4 to 8 build nothing
  const ready = reviewer.trim() !== "" && invalid === 0 && !draft;
  const draftValues = draft ? numbers(draft.type, draft.values) : null;
  const startPick = (type: string) => {
    setDraft({ type, values: {} });
    onPickChange([]);
  };
  // Leaving the review (the run moved on, another run opened) ends any picking on the drawing.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => () => onPickChange(null), []);
  // Picking on the drawing fills in what the picked entities measure; the reviewer can still type.
  const pickKey = pick?.join("|") ?? "";
  useEffect(() => {
    if (!pickKey) return;
    setDraft((d) => (d ? { ...d, values: { ...d.values, ...suggest(d.type, pickKey.split("|"), geometry, graph) } } : d));
  }, [pickKey, geometry, graph]);

  return (
    <section className="review reading-review" aria-label="Confirm what was read">
      <h2>Confirm what was read</h2>
      <p>
        Check each reading against the drawing{builds ? " before the model is built" : ""}. Correct any that are wrong: the correction is kept
        with your name, and the drawing itself is not changed.
      </p>
      <dl className="facts">
        <dt>Readings</dt>
        <dd>{readings.length}</dd>
        <dt>Below {LOW} confidence</dt>
        <dd>{low}</dd>
      </dl>
      {byFeature.length > 0 && (
        <div className="confidence-chart" role="img" aria-label="Lowest read confidence by feature">
          <p className="chart-title">Lowest read confidence by feature</p>
          {byFeature.map(([feature, c]) => (
            <div className="conf-row" key={feature}>
              <span className="conf-name">{feature}</span>
              <span className="conf-track">
                <span className={`conf-bar ${c.min < LOW ? "is-low" : ""}`} style={{ width: `${Math.round(c.min * 100)}%` }} />
              </span>
              <span className="conf-value">{Math.round(c.min * 100)}%</span>
            </div>
          ))}
        </div>
      )}
      <table className="reading-table">
        <thead>
          <tr>
            <th scope="col">Reading</th>
            <th scope="col">Value</th>
            <th scope="col">Confidence</th>
          </tr>
        </thead>
        <tbody>
          {readings.map((r) => {
            const a = r.node.attributes;
            const raw = edits[r.node.id];
            const bad = raw !== undefined && raw.trim() !== "" && !(Number(raw) > 0);
            const isChanged = r.node.id in corrections;
            const isGone = gone.has(r.group);
            return (
              <tr key={r.node.id} className={`${r.confidence < LOW ? "is-low" : ""} ${isChanged ? "is-changed" : ""}`}>
                <th scope="row">
                  <button
                    className={`link ${selection?.key === r.node.id ? "is-selected" : ""}`}
                    aria-pressed={selection?.key === r.node.id}
                    onClick={() => onSelect(selection?.key === r.node.id ? null : { key: r.node.id, handles: handlesOf(r.node) })}
                    title="Show it on the drawing"
                  >
                    {r.label}
                  </button>
                  <span className="param-source">{SOURCE_TEXT[a.association] ?? a.association}</span>
                </th>
                <td>
                  <input
                    type="number"
                    inputMode="decimal"
                    step="any"
                    min="0"
                    aria-label={`${r.label}, read as ${formatValue(a.value)} ${a.unit ?? ""}`}
                    aria-invalid={bad}
                    disabled={isGone}
                    value={raw ?? String(a.value)}
                    onChange={(e) => setEdits((m) => ({ ...m, [r.node.id]: e.target.value }))}
                  />
                  <span className="unit">{a.unit ?? ""}</span>
                  {isChanged && <span className="was">read as {formatValue(a.value)}</span>}
                  {isGone && <span className="was">{choices[r.group]?.action === "remove" ? "removed below" : "changed below"}</span>}
                </td>
                <td>
                  <span className={`conf-chip ${r.confidence < LOW ? "is-low" : ""}`}>{Math.round(r.confidence * 100)}%</span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="feature-review">
        <h3>Features</h3>
        <p className="quiet small">
          Remove a feature read in error, change one read as the wrong type, or add one that was missed. The drawing is not changed.
        </p>
        <ul className="feature-edits">
          {features.map((f) => {
            const c = choices[f.id] ?? { action: "keep" };
            const others = Object.keys(FEATURE_VALUES).filter((t) => t !== f.feature_type);
            const value = c.action === "retype" ? `retype:${c.type}` : c.action;
            return (
              <li key={f.id} className={c.action !== "keep" ? "is-changed" : undefined}>
                <button
                  className={`link ${selection?.key === f.id ? "is-selected" : ""}`}
                  aria-pressed={selection?.key === f.id}
                  onClick={() => onSelect(selection?.key === f.id ? null : { key: f.id, handles: handlesOf(f) })}
                  title="Show it on the drawing"
                >
                  {f.id}
                </button>
                <select
                  aria-label={`What to do with ${f.id}`}
                  value={value}
                  onChange={(e) => {
                    const v = e.target.value;
                    setChoices((m) => ({
                      ...m,
                      [f.id]: v.startsWith("retype:") ? { action: "retype", type: v.slice(7), values: {} } : ({ action: v } as Choice),
                    }));
                  }}
                >
                  <option value="keep">Keep as read ({f.feature_type})</option>
                  <option value="remove">Remove: not a feature</option>
                  {others.map((t) => (
                    <option key={t} value={`retype:${t}`}>
                      Change to a {t}
                    </option>
                  ))}
                </select>
                {c.action === "retype" && (
                  <ValueInputs
                    type={c.type}
                    values={c.values}
                    label={`${f.id} as a ${c.type},`}
                    onChange={(values) => setChoices((m) => ({ ...m, [f.id]: { ...c, values } }))}
                  />
                )}
              </li>
            );
          })}
          {added.map((a, i) => (
            <li key={`added-${i}`} className="is-changed">
              <span>
                New {a.type}: {(FEATURE_VALUES[a.type] ?? []).map((n) => `${n} ${a.values[n]}`).join(", ")}; from {a.handles.length}{" "}
                {a.handles.length > 1 ? "entities" : "entity"} on the drawing
              </span>
              <button className="link" onClick={() => setAdded((xs) => xs.filter((_, k) => k !== i))}>
                Undo
              </button>
            </li>
          ))}
        </ul>
        {draft ? (
          <div className="feature-draft" role="group" aria-label="Add a missed feature">
            <label>
              Type{" "}
              <select
                value={draft.type}
                onChange={(e) => {
                  setDraft({ type: e.target.value, values: {} });
                  onPickChange([]);
                }}
              >
                {Object.keys(FEATURE_VALUES).map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </label>
            <p className="quiet small">
              Click the {draft.type === "hole" ? "circle" : "arcs and lines"} that show it on the drawing ({pick?.length ?? 0} picked).
              Picked entities fill in what they measure; check the values.
            </p>
            <ValueInputs type={draft.type} values={draft.values} label={`new ${draft.type}`} onChange={(values) => setDraft({ ...draft, values })} />
            <div className="review-actions">
              <button
                disabled={!draftValues || !pick || pick.length === 0}
                onClick={() => {
                  setAdded((xs) => [...xs, { type: draft.type, values: draft.values, handles: pick ?? [] }]);
                  setDraft(null);
                  onPickChange(null);
                }}
              >
                Add the {draft.type}
              </button>
              <button
                className="secondary"
                onClick={() => {
                  setDraft(null);
                  onPickChange(null);
                }}
              >
                Cancel
              </button>
            </div>
          </div>
        ) : (
          <button className="secondary" onClick={() => startPick("hole")}>
            Add a missed feature
          </button>
        )}
      </div>
      <label htmlFor="reading-reviewer">Your name or role</label>
      <input id="reading-reviewer" value={reviewer} onChange={(e) => setReviewer(e.target.value)} placeholder="e.g. design lead" />
      {invalid > 0 && <p className="error-text">A value must be a positive number (a slot longer than it is wide).</p>}
      {draft && <p className="quiet small">Add or cancel the new feature first.</p>}
      <div className="review-actions">
        <button
          disabled={!ready}
          onClick={() =>
            onReview(
              "approve",
              reviewer.trim(),
              Object.keys(corrections).length ? corrections : undefined,
              featureEdits.length ? featureEdits : undefined,
            )
          }
        >
          {(changed ? `Apply ${changed} correction${changed > 1 ? "s" : ""}` : "Confirm the readings") +
            (builds ? " and build the model" : "")}
        </button>
        <button className="secondary" disabled={!reviewer.trim()} onClick={() => onReview("reject", reviewer.trim())}>
          Reject run
        </button>
      </div>
    </section>
  );
}
