import type { QueueItem, RunSummary } from "../types";
import { BLOCK_TITLE } from "./Results";

// Review queue across runs (plan Phase 6 console "review queue for flags"; AC-P6-07): runs waiting
// for a reviewer with the flags of the block that stopped (GET /api/review-queue), and runs that
// stopped mid-block, which can be resumed from their last checkpoint (POST /api/runs/{id}/resume).

type Props = {
  items: QueueItem[];
  stopped: RunSummary[];
  current: string | null;
  onOpen: (id: string) => void;
  onResume: (id: string) => void;
};

export function ReviewQueue({ items, stopped, current, onOpen, onResume }: Props) {
  return (
    <section className="queue" id="review-queue" aria-labelledby="h-queue">
      <h2 id="h-queue">Review queue</h2>
      {items.length === 0 && stopped.length === 0 && <p className="quiet">No run is waiting for review.</p>}
      {items.length > 0 && (
        <ol className="queue-list">
          {items.map((q) => {
            const raised = q.flags.filter((f) => f.severity !== "info");
            return (
              <li key={q.run_id}>
                <button
                  className="queue-item"
                  aria-current={q.run_id === current ? "true" : undefined}
                  onClick={() => onOpen(q.run_id)}
                >
                  <span className="run-file">{q.filename}</span>
                  <span className="run-meta">
                    <span className="run-kind">{BLOCK_TITLE[q.block] ?? q.block}</span>
                    <span>{q.run_id}</span>
                    {Object.entries(q.overrides).map(([k, v]) => (
                      <span key={k} className="run-change">
                        {k} {v} mm
                      </span>
                    ))}
                  </span>
                  <ul className="queue-flags">
                    {raised.map((f, i) => (
                      <li key={i}>
                        <span className="flag-code">{f.code}</span> <span className="flag-message">{f.message}</span>
                      </li>
                    ))}
                    {raised.length < q.flags.length && (
                      <li className="quiet">and {q.flags.length - raised.length} for information</li>
                    )}
                  </ul>
                </button>
              </li>
            );
          })}
        </ol>
      )}
      {stopped.length > 0 && (
        <>
          <h3>Stopped mid-block</h3>
          <ol className="queue-list">
            {stopped.map((r) => (
              <li key={r.run_id} className="queue-stopped">
                <button className="queue-item" onClick={() => onOpen(r.run_id)}>
                  <span className="run-file">{r.filename}</span>
                  <span className="run-meta">
                    <span>{r.run_id}</span>
                  </span>
                </button>
                <button className="secondary" onClick={() => onResume(r.run_id)}>
                  Resume
                </button>
              </li>
            ))}
          </ol>
        </>
      )}
    </section>
  );
}
