import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { DesignProposals, Disposition, ProposalDelta } from "../types";
import "../proposals.css";

// Stage D7 (OD-90): AI proposes, the engine disposes, the person decides. Proposals come from the engine
// (from what the checks found), from the model (grounded: each cites what it stands on) and from the
// person. The engine lays each out, checks and verifies the whole design, and approves, refers or rejects
// it by a fixed policy. The person fixes values, sets proposals aside, takes edits and accepts: accepting
// starts a new run, checked like any other.

type Props = {
  runId: string;
  modelAvailable: boolean;
  onAccepted: (runId: string) => void;
};

const DECISION: Record<Disposition["decision"], string> = {
  approved: "Approved",
  referred: "For you to decide",
  rejected: "Rejected",
};
const SOURCE: Record<Disposition["proposal"]["source"], string> = {
  engine: "Engine",
  model: "Model",
  person: "You",
};

function fmt(v: number | null, unit: string): string {
  if (v === null) return "–";
  return `${Number.isInteger(v) ? v : v.toFixed(1)}${unit ? ` ${unit}` : ""}`;
}

/** The key a value is fixed by: footprint, levels, entrance or a room, without the field. */
function lockKey(edit: string): string {
  const m =
    edit.match(/^room:([^.]+@\d+)\./) ??
    edit.match(/^(?:add:[^:]+:|remove:)(.+@\d+)/);
  if (m) return `room:${m[1]}`;
  if (edit.startsWith("footprint.") || edit.startsWith("cut:")) return "footprint";
  return edit.split(":=")[0];
}

function Deltas({ deltas }: { deltas: ProposalDelta[] }) {
  const moved = deltas.filter((d) => d.effect !== "same");
  if (moved.length === 0) return null;
  return (
    <table className="proposal-deltas">
      <tbody>
        {moved.map((d) => (
          <tr key={d.key} className={d.effect}>
            <th scope="row">{d.label}</th>
            <td>{fmt(d.before, d.unit)}</td>
            <td aria-hidden="true">→</td>
            <td>{fmt(d.after, d.unit)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** One disposition. Without the handlers (a plan edited in 3D, stage D9) it is shown without its actions. */
export function Card({
  d,
  onTake,
  onSetAside,
  onLock,
}: {
  d: Disposition;
  onTake?: () => void;
  onSetAside?: () => void;
  onLock?: (key: string) => void;
}) {
  const reach = Object.entries(d.reach).filter(([, n]) => n > 0);
  return (
    <li className={`proposal ${d.decision}`}>
      <div className="proposal-head">
        <span className={`proposal-decision ${d.decision}`}>
          {DECISION[d.decision]}
        </span>
        {d.rank !== null && <span className="proposal-rank">#{d.rank}</span>}
        <span className="proposal-source">{SOURCE[d.proposal.source]}</span>
        <strong>{d.proposal.title}</strong>
      </div>
      {d.proposal.why && <p className="proposal-why">{d.proposal.why}</p>}
      <ul className="proposal-edits" aria-label="Edits">
        {d.proposal.edits.map((e) => (
          <li key={e}>
            <code>{e}</code>
            {onLock && (
              <button
                className="link"
                onClick={() => onLock(lockKey(e))}
                title="Keep this value as it is: no proposal may change it"
              >
                Fix {lockKey(e)}
              </button>
            )}
          </li>
        ))}
      </ul>
      {d.gains.length > 0 && (
        <p className="proposal-gains">Gains: {d.gains.join("; ")}</p>
      )}
      {d.costs.length > 0 && (
        <p className="proposal-costs">Costs: {d.costs.join("; ")}</p>
      )}
      {d.stated_changed.length > 0 && (
        <p className="proposal-stated">
          Changes what you asked for at the start: {d.stated_changed.join(", ")}
        </p>
      )}
      {reach.length > 0 && (
        <p className="proposal-reach">
          Reaches {reach.map(([k, n]) => `${n} ${k}`).join(", ")}
        </p>
      )}
      <Deltas deltas={d.deltas} />
      <details>
        <summary>Why the engine decided this</summary>
        <ul>
          {d.rule && <li>Rule: {d.rule}</li>}
          {d.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
          {d.dominated_by && (
            <li>
              Another proposal does better on every measure: {d.dominated_by}
            </li>
          )}
          {d.proposal.cites.length > 0 && (
            <li>Cites: {d.proposal.cites.join(", ")}</li>
          )}
          <li>
            {d.validated ? "Valid" : "Not valid"};{" "}
            {d.verified ? "verified on the whole design" : "not verified"}
          </li>
        </ul>
      </details>
      {d.decision !== "rejected" && onTake && onSetAside && (
        <div className="proposal-actions">
          <button className="secondary" onClick={onTake}>
            Take
          </button>
          <button className="link" onClick={onSetAside}>
            Set aside
          </button>
        </div>
      )}
    </li>
  );
}

export function Proposals({ runId, modelAvailable, onAccepted }: Props) {
  const [result, setResult] = useState<DesignProposals | null>(null);
  const [locked, setLocked] = useState<string[]>([]);
  const [setAside, setSetAside] = useState<string[]>([]);
  const [chosen, setChosen] = useState<string[]>([]);
  const [own, setOwn] = useState("");
  const [person, setPerson] = useState<string[][]>([]);
  const [askModel, setAskModel] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      setResult(
        await api.proposals(runId, {
          locked,
          set_aside: setAside,
          chosen,
          person,
          ask_model: askModel,
          depth: 2,
        }),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }, [runId, locked, setAside, chosen, person, askModel]);

  useEffect(() => {
    load();
  }, [load]);

  // Proposals are relative to what is taken so far, so the same edit (footprint.depth:-0.5) may be taken again.
  const take = (edits: string[]) => setChosen((c) => [...c, ...edits]);
  const accept = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await api.acceptProposal(runId, chosen, locked, "architect");
      onAccepted(r.run_id);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  const shown =
    result?.dispositions.filter(
      (d) => !d.dominated_by || d.decision === "rejected",
    ) ?? [];
  const hidden = (result?.dispositions.length ?? 0) - shown.length;
  return (
    <section className="proposals" aria-label="Proposals">
      <h3>Proposals</h3>
      <p className="quiet">
        The engine, the model and you propose; the engine lays out and checks
        the whole design for each and approves, refers or rejects it. What you
        asked for at the start is never changed without you.
      </p>
      {result?.origin && (
        <p className="proposal-origin">
          Started from: <q>{result.origin.request}</q>
          {result.origin.stated.length > 0 &&
            ` · ${result.origin.stated.length} values you stated`}
          {result.origin.intents > 0 && ` · ${result.origin.intents} intents`}
        </p>
      )}
      {locked.length > 0 && (
        <p className="proposal-locked">
          Fixed:{" "}
          {locked.map((k) => (
            <button
              key={k}
              className="chip"
              onClick={() => setLocked((l) => l.filter((x) => x !== k))}
              title="Release"
            >
              {k} ×
            </button>
          ))}
        </p>
      )}
      {chosen.length > 0 && (
        <div className="proposal-chosen">
          <p>
            Taken:{" "}
            {chosen.map((e, i) => (
              <button
                key={i}
                className="chip"
                onClick={() => setChosen((c) => c.filter((_, j) => j !== i))}
                title="Drop"
              >
                {e} ×
              </button>
            ))}
          </p>
          {result?.chosen_disposition && (
            <p
              className={`proposal-decision ${result.chosen_disposition.decision}`}
            >
              Together: {DECISION[result.chosen_disposition.decision]}
              {result.chosen_disposition.reasons[0]
                ? ` · ${result.chosen_disposition.reasons[0]}`
                : ""}
            </p>
          )}
          <button
            onClick={accept}
            disabled={
              busy || result?.chosen_disposition?.decision === "rejected"
            }
          >
            Accept as a new run
          </button>
        </div>
      )}
      <div className="proposal-controls">
        <label>
          <input
            type="checkbox"
            checked={askModel}
            disabled={!modelAvailable}
            onChange={(e) => setAskModel(e.target.checked)}
          />{" "}
          Ask the model too
        </label>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const edits = own
              .split(";")
              .map((s) => s.trim())
              .filter(Boolean);
            if (edits.length) setPerson((p) => [...p, edits]);
            setOwn("");
          }}
        >
          <input
            value={own}
            onChange={(e) => setOwn(e.target.value)}
            placeholder="Your own edit, e.g. room:Kitchen@0.area:=12"
            aria-label="Propose your own edits, separated by ;"
          />
          <button className="secondary" type="submit" disabled={!own.trim()}>
            Propose
          </button>
        </form>
      </div>
      {busy && (
        <p className="quiet">
          The engine is laying out and checking each proposal…
        </p>
      )}
      {error && (
        <p className="answer-note" role="alert">
          {error}
        </p>
      )}
      {result && (
        <>
          {result.findings.length > 0 && (
            <details className="proposal-findings">
              <summary>
                {result.findings.length} finding
                {result.findings.length === 1 ? "" : "s"} the proposals answer
              </summary>
              <ul>
                {result.findings.map((f, i) => (
                  <li key={i}>
                    <code>{f.code}</code> {f.message}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {result.foresight && result.foresight.paths.length > 0 && (
            <div className="proposal-foresight">
              <h4>Looking ahead</h4>
              <p className="quiet">
                {result.foresight.explored} plans explored,{" "}
                {result.foresight.pruned} pruned, up to {result.foresight.depth}{" "}
                edits ahead.
              </p>
              <ol>
                {result.foresight.paths.map((p) => (
                  <li key={p.edits.join(" ; ")}>
                    <span
                      className={`proposal-decision ${p.disposition.decision}`}
                    >
                      {DECISION[p.disposition.decision]}
                    </span>{" "}
                    {p.steps.map((s) => s.change).join(", then ")}
                    {p.disposition.gains.length > 0 && (
                      <span className="proposal-gains">
                        {" "}
                        · {p.disposition.gains.join("; ")}
                      </span>
                    )}
                    <button className="secondary" onClick={() => take(p.edits)}>
                      Take path
                    </button>
                  </li>
                ))}
              </ol>
            </div>
          )}
          <ol className="proposal-list">
            {shown.map((d) => (
              <Card
                key={d.proposal.id}
                d={d}
                onTake={() => take(d.proposal.edits)}
                onSetAside={() => setSetAside((s) => [...s, d.proposal.id])}
                onLock={(k) =>
                  setLocked((l) => (l.includes(k) ? l : [...l, k]))
                }
              />
            ))}
          </ol>
          {hidden > 0 && (
            <p className="quiet">
              {hidden} more left out: another proposal does better on every
              measure.
            </p>
          )}
          <details className="proposal-policy">
            <summary>How the engine decides</summary>
            <ul>
              {result.policy.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
            <p className="quiet">
              Digest {result.digest.slice(0, 12)}: the same design and choices
              give the same proposals.
            </p>
          </details>
        </>
      )}
    </section>
  );
}
