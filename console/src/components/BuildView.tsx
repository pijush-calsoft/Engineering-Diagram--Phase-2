import { useState } from "react";
import type { BuildSequence, BuildTask } from "../types";

// Stage D3 (OD-86): the order the plan is built in and designed in. The Build view of the Components tab:
// a day slider (the plan shows what is built by that day), the stages with their tasks, the critical path,
// and the design phases with the loops that send the design back to an earlier phase. Each part's card
// gains a "Built" section: its stage, its days and what it waits for.

type Pick = (id: string) => void;
type Name = (id: string) => string;

const days = (d: number) => `${d.toFixed(d % 1 ? 1 : 0)} ${d === 1 ? "day" : "days"}`;
const day = (d: number) => `day ${d.toFixed(d % 1 ? 1 : 0)}`;

export function BuildView({
  seq,
  name,
  selected,
  onSelect,
  buildDay,
  onBuildDay,
}: {
  seq: BuildSequence;
  name: Name;
  selected: string | null;
  onSelect: Pick;
  buildDay: number;
  onBuildDay: (d: number) => void;
}) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const byStage = new Map<string, BuildTask[]>();
  for (const t of seq.tasks) byStage.set(t.stage, [...(byStage.get(t.stage) ?? []), t]);
  const done = seq.tasks.filter((t) => t.finish_day <= buildDay + 1e-9).length;
  const now = seq.stages.find((s) => s.start_day <= buildDay && buildDay < s.finish_day);
  const phases = new Map(seq.design_phases.map((p) => [p.id, p]));
  const toggle = (id: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const label = (t: BuildTask) => (
    <button className="link" onClick={() => t.part && onSelect(t.part)} disabled={!t.part}>
      {t.name}
    </button>
  );
  return (
    <div className="flows-view build-view">
      <p>
        {seq.tasks.length} tasks in {seq.stages.length} stages, about {days(seq.total_days)} with a crew for every task that can
        start. Rates are placeholders: this is an order, not a programme.
      </p>
      <label className="build-slider">
        <span>
          Built by <strong>{day(buildDay)}</strong>: {done} of {seq.tasks.length} tasks
          {now ? `, ${now.name[0].toLowerCase() + now.name.slice(1)} under way` : buildDay >= seq.total_days ? ", finished" : ""}
        </span>
        <input
          type="range"
          min={0}
          max={Math.ceil(seq.total_days)}
          step={0.5}
          value={buildDay}
          onChange={(e) => onBuildDay(Number(e.target.value))}
          aria-label="Day of the build shown on the plan"
        />
      </label>
      {seq.issues.length > 0 && (
        <div className="flag severity-info" role="status">
          <strong>The order needs a look</strong>
          <ul>
            {seq.issues.map((i, n) => (
              <li key={n}>{i.message}</li>
            ))}
          </ul>
        </div>
      )}
      <h3>Stages</h3>
      <ol className="build-stages">
        {[...seq.stages]
          .sort((p, q) => p.order - q.order)
          .map((s) => {
            const tasks = (byStage.get(s.id) ?? []).sort((p, q) => p.start_day - q.start_day || p.id.localeCompare(q.id));
            const isOpen = open.has(s.id) || (!!selected && tasks.some((t) => t.part === selected));
            const state = s.finish_day <= buildDay ? "done" : s.start_day <= buildDay ? "now" : "later";
            return (
              <li key={s.id} className={`build-stage ${state}`}>
                <button className="component-twist" aria-expanded={isOpen} aria-label={`${isOpen ? "Close" : "Open"} ${s.name}`} onClick={() => toggle(s.id)}>
                  {isOpen ? "▾" : "▸"}
                </button>
                <span className="build-stage-name">{s.name}</span>
                <span className="quiet small">
                  {" "}
                  {day(s.start_day)} to {day(s.finish_day)}, {s.tasks} {s.tasks === 1 ? "task" : "tasks"}
                </span>
                {isOpen && (
                  <ul className="build-tasks">
                    {tasks.map((t) => (
                      <li key={t.id} className={t.part === selected ? "on" : undefined}>
                        {label(t)}
                        <span className="quiet small">
                          {" "}
                          {day(t.start_day)}–{t.finish_day.toFixed(1)}
                        </span>
                        {t.critical && <span className="flag-word small"> critical</span>}
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            );
          })}
      </ol>
      <h3>Critical path</h3>
      <p className="small">
        Delay any of these and the end moves:{" "}
        {seq.critical_path.map((id, n) => {
          const t = seq.tasks.find((x) => x.id === id);
          return (
            <span key={id}>
              {n > 0 && " → "}
              {t?.part ? (
                <button className="link" onClick={() => onSelect(t.part!)}>
                  {name(t.part)}
                </button>
              ) : (
                (t?.name ?? id)
              )}
            </span>
          );
        })}
      </p>
      <h3>Design order</h3>
      <ol className="design-phases small">
        {seq.design_phases.map((p) => (
          <li key={p.id}>
            <strong>{p.name}</strong>: {p.decides} <span className="quiet">({p.components.length})</span>
          </li>
        ))}
      </ol>
      {seq.design_loops.length > 0 && (
        <>
          <p className="small">Where a later phase sends the design back:</p>
          <ul className="small">
            {seq.design_loops.map((l) => (
              <li key={`${l.source_phase}-${l.target_phase}`}>
                {phases.get(l.source_phase)?.name} → {phases.get(l.target_phase)?.name}: {l.count} links ({l.kinds.join(", ")}); {l.meaning}.{" "}
                <span className="quiet">For example {l.example}.</span>
              </li>
            ))}
          </ul>
        </>
      )}
      <details className="small">
        <summary>What this order assumes</summary>
        <ul>
          {seq.assumptions.map((a) => (
            <li key={a}>{a}</li>
          ))}
          <li>Every rate, curing wait and convention is illustrative (OD-80, OD-86).</li>
        </ul>
      </details>
    </div>
  );
}

// The card's "Built" section for a part: its stage, its days, and what it waits for.
export function BuildSection({ part, seq, name, onSelect }: { part: string; seq: BuildSequence; name: Name; onSelect: Pick }) {
  const t = seq.tasks.find((x) => x.part === part);
  if (!t) return null;
  const tasks = new Map(seq.tasks.map((x) => [x.id, x]));
  const stage = seq.stages.find((s) => s.id === t.stage);
  return (
    <dl className="component-links">
      <div>
        <dt>Built</dt>
        <dd>
          {stage?.name}, {day(t.start_day)} to {t.finish_day.toFixed(1)}
          {t.quantity !== null && t.unit && (
            <span className="quiet small">
              {" "}
              ({t.quantity} {t.unit === "m2" ? "m²" : t.unit})
            </span>
          )}
          {t.critical ? <span className="flag-word small"> critical</span> : <span className="quiet small"> ({days(t.float_days)} to spare)</span>}
        </dd>
      </div>
      {t.after.length > 0 && (
        <div>
          <dt>After</dt>
          <dd>
            {t.after.map((a, n) => {
              const before = tasks.get(a.task);
              return (
                <span key={a.task}>
                  {n > 0 && "; "}
                  {before?.part ? (
                    <button className="link" onClick={() => onSelect(before.part!)}>
                      {name(before.part)}
                    </button>
                  ) : (
                    (before?.name ?? a.task)
                  )}
                  <span className="quiet small">
                    {" "}
                    ({a.reason}
                    {a.lag_days > 0 ? `, then ${days(a.lag_days)} to cure` : ""})
                  </span>
                </span>
              );
            })}
          </dd>
        </div>
      )}
    </dl>
  );
}
