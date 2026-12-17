import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { ModelUnavailable } from "./Chat";
import { Proposals } from "./Proposals";
import type { ChatStatus, DesignChatReply, RunView } from "../types";

// Design chat (OD-79): describe a floor plan, or change the one on screen. The model writes a typed
// brief through the Model Gateway; the layout checks it before anything runs, and each change is a new
// run, so earlier plans stay as they were.

type Turn = { role: "person" | "assistant"; text: string; reply?: DesignChatReply; runId?: string | null };

type Props = {
  status: ChatStatus | null;
  runId: string | null; // the floor-plan run on screen, if any
  view: RunView | null;
  onStarted: (runId: string) => void;
  onNew: () => void;
  onAnswered: () => void;
};

const START = [
  "A 2-bedroom flat about 12 by 9 m, living room facing south",
  "A two-storey house: open kitchen and living room downstairs, three bedrooms and a bathroom upstairs",
  "A studio flat with a shower room",
];
const CHANGE = ["Make the kitchen 4 m wide", "Add a study", "Put the living room on the north side"];

function money(usd: number): string {
  return usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`;
}

export function DesignChat({ status, runId, view, onStarted, onNew, onAnswered }: Props) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const own = useRef<Set<string>>(new Set());
  const log = useRef<HTMLDivElement>(null);
  const editing = runId && view?.pipeline === "floor_plan" ? view : null;

  // Opening a plan this chat did not just make shows the conversation that led to it.
  useEffect(() => {
    if (!runId || own.current.has(runId)) return;
    if (!view || view.pipeline !== "floor_plan") return;
    api
      .design(runId)
      .then((history) =>
        setTurns(
          history.flatMap((d): Turn[] => [
            { role: "person", text: d.request },
            {
              role: "assistant",
              text: d.reply,
              reply: { reply: d.reply, run_id: null, changes: d.changes, questions: [], assumptions: d.assumptions, problems: [], cost_usd: 0 },
            },
          ]),
        ),
      )
      .catch(() => undefined);
  }, [runId, view]);

  useEffect(() => {
    log.current?.scrollTo({ top: log.current.scrollHeight });
  }, [turns]);

  const send = async (message: string) => {
    const m = message.trim();
    if (!m || busy) return;
    setBusy(true);
    setError(null);
    const history = turns.map((t) => ({ role: t.role, text: t.text }));
    setTurns((t) => [...t, { role: "person", text: m }]);
    setText("");
    try {
      const reply = await api.designChat(m, editing ? runId : null, history);
      setTurns((t) => [...t, { role: "assistant", text: reply.reply, reply, runId: reply.run_id }]);
      if (reply.run_id) {
        own.current.add(reply.run_id);
        onStarted(reply.run_id);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      onAnswered();
    }
  };

  const fresh = () => {
    setTurns([]);
    setError(null);
    onNew();
  };

  if (status && !status.available) {
    return (
      <section className="chat design-chat" aria-label="Design a floor plan">
        <ModelUnavailable reason={status.reason} what="The design chat needs a model connection" />
        {/* The engine proposes without the model (stage D7): a designed plan can still be improved. */}
        {editing && runId && (
          <Proposals key={runId} runId={runId} modelAvailable={false} onAccepted={(id) => onStarted(id)} />
        )}
      </section>
    );
  }
  if (view?.pipeline === "floor_plan_read") {
    return (
      <section className="chat design-chat" aria-label="Design a floor plan">
        <p className="quiet">
          This plan was read from {view.upload?.filename ?? "a drawing"}: change the drawing and upload it again. Changing a
          read plan through chat comes later (OD-82).
        </p>
        <button className="secondary" onClick={fresh}>
          New design
        </button>
      </section>
    );
  }
  return (
    <section className="chat design-chat" aria-label="Design a floor plan">
      <div className="design-mode">
        {editing ? (
          <>
            <span>
              Changing <strong>{view?.design?.title ?? "this plan"}</strong>: each change is a new run.
            </span>
            <button className="secondary" onClick={fresh}>
              New design
            </button>
          </>
        ) : (
          <span>Describe the floor plan you want.</span>
        )}
      </div>
      <div className="chat-log" ref={log} aria-live="polite">
        {turns.length === 0 && (
          <>
            <p className="quiet">
              Say what rooms you need, roughly how big, and anything about sides or storeys. The platform lays the plan out,
              draws it and builds a 3D model; anything you did not say is listed as an assumption for you to check.
            </p>
            <div className="suggestions">
              {(editing ? CHANGE : START).map((s) => (
                <button key={s} className="suggestion" onClick={() => send(s)} disabled={busy}>
                  {s}
                </button>
              ))}
            </div>
          </>
        )}
        {turns.map((t, i) =>
          t.role === "person" ? (
            <p key={i} className="question">
              {t.text}
            </p>
          ) : (
            <div key={i} className="answer">
              <p>{t.text}</p>
              {t.reply && t.reply.changes.length > 0 && (
                <ul className="design-list" aria-label="Changes">
                  {t.reply.changes.map((c) => (
                    <li key={c}>{c}</li>
                  ))}
                </ul>
              )}
              {t.reply && t.reply.assumptions.length > 0 && (
                <details className="design-assumptions">
                  <summary>
                    {t.reply.assumptions.length} assumption{t.reply.assumptions.length === 1 ? "" : "s"} to check
                  </summary>
                  <ul>
                    {t.reply.assumptions.map((a) => (
                      <li key={a}>{a}</li>
                    ))}
                  </ul>
                </details>
              )}
              {t.reply?.questions.map((q) => (
                <p key={q} className="answer-note">
                  {q}
                </p>
              ))}
              {t.reply?.problems.map((p) => (
                <p key={p} className="answer-note">
                  {p}
                </p>
              ))}
              {t.reply?.engine && (
                <p className={`proposal-decision ${t.reply.engine.decision}`}>
                  Engine: {t.reply.engine.decision}
                  {t.reply.engine.reasons[0] ? ` · ${t.reply.engine.reasons[0]}` : ""}
                </p>
              )}
              {t.runId && <p className="answer-cost">Laid out as run {t.runId}{t.reply?.cost_usd ? `, ${money(t.reply.cost_usd)}` : ""}</p>}
            </div>
          ),
        )}
        {busy && <p className="quiet">Working out the brief…</p>}
        {error && (
          <p className="answer-note" role="alert">
            {error}
          </p>
        )}
      </div>
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          send(text);
        }}
      >
        <textarea
          className="composer-input"
          rows={2}
          value={text}
          placeholder={editing ? "Ask for a change" : "Describe the floor plan"}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send(text);
            }
          }}
          aria-label={editing ? "Ask for a change to the plan" : "Describe the floor plan"}
        />
        <button className="composer-send" type="submit" disabled={busy || !text.trim()}>
          Send
        </button>
      </form>
      {editing && runId && !busy && (
        <Proposals
          key={runId}
          runId={runId}
          modelAvailable={!!status?.available}
          onAccepted={(id) => {
            own.current.add(id);
            onStarted(id);
          }}
        />
      )}
      {status?.available && <p className="chat-meta">Briefs written by {status.model} through the Model Gateway.</p>}
    </section>
  );
}
