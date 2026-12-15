import type { DesignIntent, Intent, IntentChange, IntentKind, IntentVerdict } from "../types";

// Stage D4 (OD-87): design intent. What the plan must keep and why (from the brief, the pack's rules and
// the plan as it stands), each checked on this plan; and, for a change, what became of the earlier plan's
// intents. Each part's card gains a "Meant to" section with the intents about it.

type Pick = (id: string) => void;

const KINDS: [IntentKind, string, string][] = [
  ["requirement", "Asked for", "what the brief asks for"],
  ["rule", "Rules", "the pack's least sizes, door widths and daylight (illustrative)"],
  ["function", "Use", "how the plan works now: every room reached, without passing through a private room"],
  ["structure", "Structure", "how the plan stands now: walls on walls, no columns, the load in balance"],
];

const VERDICT: Record<IntentVerdict, string> = {
  broken: "Broken by the change",
  changed_by_request: "Changed as asked",
  dropped_by_request: "Dropped as asked",
  gone: "No longer applies",
  new: "New",
  kept: "Kept",
};
const ORDER: IntentVerdict[] = ["broken", "changed_by_request", "dropped_by_request", "gone", "new", "kept"];

function Status({ i }: { i: Intent }) {
  if (i.status === "holds") return <span className="intent-ok small">holds</span>;
  if (i.status === "broken") return <span className="flag-word small">does not hold</span>;
  return <span className="quiet small">not checked</span>;
}

function Row({ i, onSelect }: { i: Intent; onSelect: Pick }) {
  const part = i.parts.find((p) => p !== "building");
  return (
    <li className={`intent intent-${i.status}`}>
      {part ? (
        <button className="link" onClick={() => onSelect(part)}>
          {i.statement}
        </button>
      ) : (
        i.statement
      )}{" "}
      <Status i={i} />
      <span className="quiet small">
        {" "}
        {i.measured}
        {i.status !== "holds" && i.expected ? `, needs ${i.expected}` : ""}
      </span>
    </li>
  );
}

function Changes({ changes, byId, onSelect }: { changes: IntentChange[]; byId: Map<string, Intent>; onSelect: Pick }) {
  const groups = new Map<IntentVerdict, IntentChange[]>();
  for (const c of changes) groups.set(c.verdict, [...(groups.get(c.verdict) ?? []), c]);
  const broken = groups.get("broken")?.length ?? 0;
  return (
    <section>
      <h3>Against the earlier plan</h3>
      <p className={broken ? "flag severity-review" : "quiet"} role="status">
        {broken
          ? `The change breaks ${broken} of what the earlier plan kept: the run stops for a person to look.`
          : "The change keeps everything the earlier plan kept that it did not ask to change."}{" "}
        {ORDER.filter((v) => groups.get(v)?.length)
          .map((v) => `${groups.get(v)!.length} ${VERDICT[v].toLowerCase()}`)
          .join(", ")}
        .
      </p>
      {ORDER.filter((v) => v !== "kept" && groups.get(v)?.length).map((v) => (
        <details key={v} open={v === "broken"}>
          <summary>
            {VERDICT[v]} ({groups.get(v)!.length})
          </summary>
          <ul className="intent-list">
            {groups.get(v)!.map((c) => {
              const part = byId.get(c.intent)?.parts.find((p) => p !== "building");
              return (
                <li key={c.intent} className={`intent intent-${v}`}>
                  {part ? (
                    <button className="link" onClick={() => onSelect(part)}>
                      {c.statement}
                    </button>
                  ) : (
                    c.statement
                  )}
                  <span className="quiet small">
                    {" "}
                    {c.before && c.after ? `${c.before} → ${c.after}` : c.after || c.before}
                    {c.note ? `; ${c.note}` : ""}
                  </span>
                </li>
              );
            })}
          </ul>
        </details>
      ))}
    </section>
  );
}

export function IntentView({ di, onSelect }: { di: DesignIntent; onSelect: Pick }) {
  const byId = new Map(di.intents.map((i) => [i.id, i]));
  const unmet = di.intents.filter((i) => i.status === "broken");
  return (
    <div className="flows-view intent-view">
      <p>
        {di.intents.length} things this plan is meant to keep, each checked on it and again on every change:{" "}
        {di.intents.length - unmet.length} hold
        {unmet.length > 0 && <strong>, {unmet.length} do not</strong>}.
      </p>
      {di.changes.length > 0 && <Changes changes={di.changes} byId={byId} onSelect={onSelect} />}
      {KINDS.map(([kind, title, what]) => {
        const items = di.intents.filter((i) => i.kind === kind);
        if (!items.length) return null;
        const bad = items.filter((i) => i.status !== "holds").length;
        return (
          <details key={kind} open={bad > 0}>
            <summary>
              {title} <span className="quiet small">({items.length}{bad ? `, ${bad} not holding` : ""}): {what}</span>
            </summary>
            <ul className="intent-list">
              {[...items]
                .sort((a, b) => Number(a.status === "holds") - Number(b.status === "holds"))
                .map((i) => (
                  <Row key={i.id} i={i} onSelect={onSelect} />
                ))}
            </ul>
          </details>
        );
      })}
    </div>
  );
}

export function IntentSection({ part, di }: { part: string; di: DesignIntent }) {
  const mine = di.intents.filter((i) => i.parts.includes(part));
  if (!mine.length) return null;
  return (
    <dl className="component-links">
      <div>
        <dt>Meant to</dt>
        <dd>
          <ul className="intent-list">
            {mine.map((i) => (
              <li key={i.id} className={`intent intent-${i.status}`} title={i.why}>
                {i.statement} <Status i={i} />
                <span className="quiet small"> {i.why}</span>
              </li>
            ))}
          </ul>
        </dd>
      </div>
    </dl>
  );
}
