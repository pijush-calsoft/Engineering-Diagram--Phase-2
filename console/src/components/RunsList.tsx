import { useMemo, useState } from "react";
import type { RunSummary } from "../types";

// Files and runs on this console's data folder (plan Phase 6 console: "files"), newest first.
// The server keeps them across restarts; a run stopped mid-block by a restart shows as Stopped.

const KIND_TEXT: Record<string, string> = {
  dxf: "DXF",
  dwg: "DWG",
  pdf: "PDF",
  image: "Scan",
  step: "STEP",
  iges: "IGES",
  stl: "STL",
  floor_plan: "PLAN",
};

const STATE_TEXT: Record<string, string> = {
  completed: "Completed",
  awaiting_review: "Needs review",
  stopped: "Stopped",
  rejected: "Rejected",
  unknown: "Starting",
};

function age(started: number): string {
  const s = Math.max(0, Date.now() / 1000 - started);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

type Props = {
  runs: RunSummary[];
  current: string | null;
  onOpen: (id: string) => void;
  onCollapse: () => void;
};

export function RunsList({ runs, current, onOpen, onCollapse }: Props) {
  const [query, setQuery] = useState("");
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? runs.filter((r) => `${r.filename} ${r.kind}`.toLowerCase().includes(q)) : runs;
  }, [runs, query]);

  return (
    <aside className="runs" aria-label="Runs">
      <div className="runs-head">
        <h2>
          Runs <span className="count">{runs.length}</span>
        </h2>
        <button className="icon-btn" onClick={onCollapse} aria-label="Hide the runs list" title="Hide the runs list">
          «
        </button>
      </div>
      {runs.length > 3 && (
        <input
          className="runs-filter"
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Filter by file name or type"
          aria-label="Filter runs"
        />
      )}
      {runs.length === 0 ? (
        <p className="quiet">Runs you start appear here.</p>
      ) : shown.length === 0 ? (
        <p className="quiet">No run matches “{query}”.</p>
      ) : (
        <ol>
          {shown.map((r) => {
            const state = r.running ? "running" : r.state;
            return (
              <li key={r.run_id}>
                <button
                  className={`run-item state-${state}`}
                  aria-current={r.run_id === current ? "true" : undefined}
                  onClick={() => onOpen(r.run_id)}
                >
                  <span className={`kind-badge kind-${r.kind}`}>{KIND_TEXT[r.kind] ?? r.kind}</span>
                  <span className="run-main">
                    <span className="run-file" title={r.filename}>
                      {r.filename}
                    </span>
                    <span className="run-meta">
                      <span className={`dot dot-${state}`} aria-hidden="true" />
                      <span>{r.running ? "Running" : STATE_TEXT[r.state] ?? r.state}</span>
                      <span aria-hidden="true">·</span>
                      <span>{age(r.started)}</span>
                      {Object.entries(r.overrides ?? {}).map(([name, v]) => (
                        <span key={name} className="run-change">
                          {name} {v} mm
                        </span>
                      ))}
                    </span>
                    {r.data_class === "client" && <span className="run-client">Client data</span>}
                  </span>
                </button>
              </li>
            );
          })}
        </ol>
      )}
    </aside>
  );
}
