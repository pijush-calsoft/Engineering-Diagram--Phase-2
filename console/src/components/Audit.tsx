import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { LineageRecord, RunView } from "../types";
import { BLOCK_TITLE } from "./Results";

// Audit trail of the open run (plan Phase 6 Audit task 1, console "audit trail"; AC-P6-05, AC-P6-07):
// the element-level lineage records (GET /api/runs/{id}/lineage) as a filterable table with block,
// kind, item, source level, reviewer and model used. A record with locators on the drawing
// highlights them there when clicked (AC-P6-06). The JSONL and OpenLineage exports download as files.

const LEVEL_TEXT: Record<string, string> = {
  element: "own",
  inherited: "inherited",
  artifact: "artifact",
};

const SHOWN = 150; // rows drawn before "Show all" (a large drawing has hundreds of records)

type Props = {
  runId: string | null;
  view: RunView | null;
  active: boolean;
  selectedKey: string | null;
  onTrace: (key: string, handles: Set<string>) => void;
};

function kindText(kind: string): string {
  return kind.replace(/_/g, " ").replace(".", " · ");
}

function reviewText(r: LineageRecord["review"]): string {
  if (!r) return "";
  if (r.decision === "pending") return "review pending";
  const verb = r.decision === "approve" ? "approved" : r.decision === "reject" ? "rejected" : r.decision;
  return r.reviewer ? `${verb} by ${r.reviewer}` : verb;
}

export function Audit({ runId, view, active, selectedKey, onTrace }: Props) {
  const [records, setRecords] = useState<LineageRecord[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [block, setBlock] = useState("");
  const [kind, setKind] = useState("");
  const [level, setLevel] = useState("");
  const [text, setText] = useState("");
  const [onDrawing, setOnDrawing] = useState(false);
  const [all, setAll] = useState(false);
  const file = view?.upload?.file_id ?? null;
  // Fetch again when the run moves on: a new block's outputs, a review decision.
  const stamp = view ? `${view.artifacts.length}:${view.status.state}:${view.status.results.length}:${view.running}` : "";

  useEffect(() => {
    setRecords(null);
    setBlock("");
    setKind("");
    setLevel("");
    setText("");
    setAll(false);
  }, [runId]);

  useEffect(() => {
    if (!active || !runId || !view) return;
    let live = true;
    api
      .lineage(runId)
      .then((r) => live && (setRecords(r), setError(null)))
      .catch((e) => live && setError(`Cannot read the audit trail: ${(e as Error).message}`));
    return () => {
      live = false;
    };
  }, [active, runId, stamp]); // eslint-disable-line react-hooks/exhaustive-deps

  const handlesOf = useMemo(
    () => (r: LineageRecord) =>
      new Set(r.sources.filter((s) => s.handle && (!file || s.file_id === file)).map((s) => s.handle as string)),
    [file],
  );
  const blocks = useMemo(() => [...new Set(records?.map((r) => r.block))], [records]);
  const kinds = useMemo(
    () => [...new Set(records?.filter((r) => !block || r.block === block).map((r) => r.item_kind))].sort(),
    [records, block],
  );
  const shown = useMemo(() => {
    const q = text.trim().toLowerCase();
    return (records ?? []).filter(
      (r) =>
        (!block || r.block === block) &&
        (!kind || r.item_kind === kind) &&
        (!level || r.source_level === level) &&
        (!onDrawing || handlesOf(r).size > 0) &&
        (!q || `${r.label} ${r.item_kind} ${r.pointer}`.toLowerCase().includes(q)),
    );
  }, [records, block, kind, level, onDrawing, text, handlesOf]);

  if (!runId) return <p className="quiet audit">Open a run to see its audit trail.</p>;

  return (
    <div className="audit">
      <p className="audit-downloads">
        <a className="button-link" href={api.lineageJsonlUrl(runId)} download>
          Lineage (JSONL)
        </a>
        <a className="button-link" href={api.openLineageUrl(runId)} download={`${runId}-openlineage.json`}>
          OpenLineage events
        </a>
      </p>
      {error && <p className="error-text">{error}</p>}
      {!records && !error && <p className="quiet">Reading the audit trail…</p>}
      {records && (
        <>
          <div className="audit-filters" role="group" aria-label="Filter the audit trail">
            <div className="audit-field">
              <label htmlFor="audit-block">Block</label>
              <select id="audit-block" value={block} onChange={(e) => (setBlock(e.target.value), setKind(""))}>
                <option value="">All blocks</option>
                {blocks.map((b) => (
                  <option key={b} value={b}>
                    {BLOCK_TITLE[b] ?? b}
                  </option>
                ))}
              </select>
            </div>
            <div className="audit-field">
              <label htmlFor="audit-kind">Kind</label>
              <select id="audit-kind" value={kind} onChange={(e) => setKind(e.target.value)}>
                <option value="">All kinds</option>
                {kinds.map((k) => (
                  <option key={k} value={k}>
                    {kindText(k)}
                  </option>
                ))}
              </select>
            </div>
            <div className="audit-field">
              <label htmlFor="audit-level">Source</label>
              <select id="audit-level" value={level} onChange={(e) => setLevel(e.target.value)}>
                <option value="">Any level</option>
                <option value="element">Own locators</option>
                <option value="inherited">Inherited</option>
                <option value="artifact">Artifact only</option>
              </select>
            </div>
            <div className="audit-field">
              <label htmlFor="audit-text">Item</label>
              <input id="audit-text" type="search" value={text} placeholder="e.g. thickness" onChange={(e) => setText(e.target.value)} />
            </div>
            <label className="audit-check">
              <input type="checkbox" checked={onDrawing} onChange={(e) => setOnDrawing(e.target.checked)} />
              On the drawing only
            </label>
          </div>
          <p className="quiet small" aria-live="polite">
            {shown.length} of {records.length} records
          </p>
          <div className="table-scroll">
            <table className="audit-table">
              <thead>
                <tr>
                  <th scope="col">Item</th>
                  <th scope="col">Block</th>
                  <th scope="col">Source</th>
                  <th scope="col">Reviewer, model</th>
                </tr>
              </thead>
              <tbody>
                {(all ? shown : shown.slice(0, SHOWN)).map((r) => {
                  const handles = handlesOf(r);
                  const key = `lineage:${r.item_id}`;
                  const models = [...new Set(r.model_calls.map((c) => c.model).filter(Boolean))].join(", ");
                  return (
                    <tr key={r.item_id} className={selectedKey === key ? "is-selected" : undefined}>
                      <td>
                        <button
                          className="audit-item"
                          aria-pressed={selectedKey === key}
                          disabled={handles.size === 0}
                          title={handles.size ? "Highlight its source on the drawing" : "No locator on the drawing"}
                          onClick={() => onTrace(key, handles)}
                        >
                          <span className="audit-label">{r.label || r.pointer || r.item_kind}</span>
                          <span className="audit-kind">{kindText(r.item_kind)}</span>
                        </button>
                      </td>
                      <td>{(BLOCK_TITLE[r.block] ?? r.block).replace(/ .*/, "")}</td>
                      <td>
                        {LEVEL_TEXT[r.source_level] ?? r.source_level}
                        {handles.size > 0 && <span className="audit-on">{handles.size} on drawing</span>}
                      </td>
                      <td>
                        {reviewText(r.review)}
                        {models && <span className="audit-model">{models}</span>}
                        {!r.review && !models && <span className="quiet">–</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {!all && shown.length > SHOWN && (
            <button className="secondary audit-more" onClick={() => setAll(true)}>
              Show all {shown.length}
            </button>
          )}
        </>
      )}
    </div>
  );
}
