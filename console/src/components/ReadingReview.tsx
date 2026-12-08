import { useMemo, useState } from "react";
import { formatValue } from "../geometry";
import type { DesignGraph, DesignNode, RunView } from "../types";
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

type Props = {
  graph: DesignGraph;
  view: RunView;
  selection: Selection;
  onSelect: (s: Selection) => void;
  onReview: (decision: "approve" | "reject", reviewer: string, corrections?: Record<string, number>) => void;
};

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

export function ReadingReview({ graph, view, selection, onSelect, onReview }: Props) {
  const [reviewer, setReviewer] = useState("");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const readings = useMemo(() => readingsOf(graph), [graph]);
  const stop = view.status.results.at(-1);
  const metric = stop ? (Object.values(stop.metrics ?? {})[0] as { confidence?: Record<string, { min: number; mean: number }> } | undefined) : undefined;
  const byFeature = Object.entries(metric?.confidence ?? {});
  const low = readings.filter((r) => r.confidence < LOW).length;

  const corrections: Record<string, number> = {};
  let invalid = 0;
  for (const r of readings) {
    const raw = edits[r.node.id];
    if (raw === undefined || raw.trim() === "") continue;
    const v = Number(raw);
    if (!Number.isFinite(v) || v <= 0) invalid += 1;
    else if (v !== r.node.attributes.value) corrections[r.node.id] = v;
  }
  const changed = Object.keys(corrections).length;
  const builds = !!view.domain_pack; // without a domain pack (an upload) blocks 4 to 8 build nothing
  const ready = reviewer.trim() !== "" && invalid === 0;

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
                    value={raw ?? String(a.value)}
                    onChange={(e) => setEdits((m) => ({ ...m, [r.node.id]: e.target.value }))}
                  />
                  <span className="unit">{a.unit ?? ""}</span>
                  {isChanged && <span className="was">read as {formatValue(a.value)}</span>}
                </td>
                <td>
                  <span className={`conf-chip ${r.confidence < LOW ? "is-low" : ""}`}>{Math.round(r.confidence * 100)}%</span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <label htmlFor="reading-reviewer">Your name or role</label>
      <input id="reading-reviewer" value={reviewer} onChange={(e) => setReviewer(e.target.value)} placeholder="e.g. design lead" />
      {invalid > 0 && <p className="error-text">A value must be a positive number.</p>}
      <div className="review-actions">
        <button disabled={!ready} onClick={() => onReview("approve", reviewer.trim(), changed ? corrections : undefined)}>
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
