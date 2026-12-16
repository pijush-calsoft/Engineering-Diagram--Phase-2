import type { DomainKnowledge, KnowledgeRule } from "../types";

// Stage D5 (OD-88): the pack's rule base. The Rules view of the Components tab: whether a building code is
// chosen, the relations between the pack's files, the rules by category with their values, reasons and the
// parts they apply to, the room types, and every setting with its unit and meaning. Each part's card gains a
// "Rules" section with the rules that apply to it.

type Pick = (id: string) => void;
type Name = (id: string) => string;

const UNIT: Record<string, string> = { m2: "m²", ratio: "", "kN/m3": "kN/m³", "kN/m2": "kN/m²" };
const CATEGORY: [string, string][] = [
  ["space", "Space"],
  ["access", "Access"],
  ["daylight", "Daylight"],
  ["services", "Services"],
];

export function limit(r: KnowledgeRule): string {
  if (r.comparison === "exists") return r.quantity;
  if (r.value === null) return "no value";
  const unit = r.unit ? (UNIT[r.unit] ?? r.unit) : "";
  return `${r.comparison === ">=" ? "at least" : r.comparison} ${r.value}${unit ? ` ${unit}` : ""}`;
}

function show(v: unknown): string {
  if (Array.isArray(v)) return v.join(", ");
  if (v !== null && typeof v === "object")
    return Object.entries(v as Record<string, unknown>)
      .filter(([k]) => !k.endsWith("note") && k !== "source")
      .map(([k, x]) => `${k} ${String(x)}`)
      .join(", ");
  return String(v);
}

function Parts({ r, name, onSelect }: { r: KnowledgeRule; name: Name; onSelect: Pick }) {
  return r.parts.length > 0 ? (
    <button className="link small" onClick={() => onSelect(r.parts[0])} title={r.parts.map(name).join(", ")}>
      {r.parts.length} {r.parts.length === 1 ? "part" : "parts"}
    </button>
  ) : (
    <span className="quiet small">nothing in this plan</span>
  );
}

export function RulesView({ dk, name, onSelect }: { dk: DomainKnowledge; name: Name; onSelect: Pick }) {
  const typeName = (t: string | null) => dk.room_types.find((x) => x.type === t)?.name ?? t ?? "";
  const holding = dk.relations.filter((r) => r.holds).length;
  const broken = dk.relations.filter((r) => r.holds === false);
  return (
    <div className="flows-view rules-view">
      <p>
        {dk.rules.length} rules and {dk.settings.length} settings in the <strong>{dk.pack}</strong> pack
        {dk.illustrative ? ", all illustrative" : ""}.{" "}
        {dk.code.name ? `Building code: ${dk.code.name}.` : `No building code is chosen (${dk.code.decision ?? "open"}), so no rule cites a clause.`}
      </p>
      {dk.issues.length > 0 && (
        <div className={`flag ${broken.length ? "severity-review" : "severity-info"}`} role="status">
          <strong>{dk.issues.length} in the pack to look at</strong>
          <ul>
            {dk.issues.map((i, n) => (
              <li key={n}>{i.message}</li>
            ))}
          </ul>
        </div>
      )}
      <details open={broken.length > 0}>
        <summary>
          Between files <span className="quiet small">({holding} of {dk.relations.length} hold)</span>
        </summary>
        <ul className="intent-list">
          {dk.relations.map((r) => (
            <li key={r.id} className={`intent intent-${r.holds === false ? "broken" : "holds"}`}>
              {r.why} <span className="quiet small">{r.statement}</span>{" "}
              {r.holds ? <span className="intent-ok small">holds</span> : <span className="flag-word small">{r.holds === false ? "does not hold" : "not checked"}</span>}
              {r.detail && <span className="quiet small"> ({r.detail})</span>}
            </li>
          ))}
        </ul>
      </details>
      {CATEGORY.map(([cat, title]) => {
        const rules = dk.rules.filter((r) => r.category === cat);
        if (!rules.length) return null;
        const families = new Map<string, KnowledgeRule[]>();
        for (const r of rules) families.set(r.family, [...(families.get(r.family) ?? []), r]);
        return (
          <details key={cat} open={cat === "space"}>
            <summary>
              {title} <span className="quiet small">({rules.length})</span>
            </summary>
            <ul className="intent-list">
              {[...families.values()].map((fam) => {
                const head = fam[0];
                return (
                  <li key={head.family} title={head.quantity}>
                    <strong>{head.title}</strong>
                    {!head.room_type && `: ${limit(head)}`}{" "}
                    <span className="quiet small">
                      {head.why}.{head.clause ? ` Clause ${head.clause}.` : ""}
                      {head.reference ? ` Compared with ${head.reference}.` : ""}
                    </span>{" "}
                    {head.room_type ? (
                      <ul className="rule-values">
                        {fam.map((r) => (
                          <li key={r.id}>
                            {typeName(r.room_type)}: {limit(r)} <Parts r={r} name={name} onSelect={onSelect} />
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <Parts r={head} name={name} onSelect={onSelect} />
                    )}
                  </li>
                );
              })}
            </ul>
          </details>
        );
      })}
      <details>
        <summary>
          Room types <span className="quiet small">({dk.room_types.length})</span>
        </summary>
        <ul className="intent-list">
          {dk.room_types.map((t) => (
            <li key={t.type}>
              <strong>{t.name}</strong>{" "}
              <span className="quiet small">
                {[t.habitable ? "habitable" : "not habitable", t.private && "private", t.wet && "wet", `daylight: ${t.daylight}`]
                  .filter(Boolean)
                  .join(", ")}
                ; {t.rules.length} rules
              </span>
            </li>
          ))}
        </ul>
      </details>
      <details>
        <summary>
          Settings <span className="quiet small">({dk.settings.length})</span>
        </summary>
        <ul className="intent-list">
          {dk.settings.map((s) => (
            <li key={s.at}>
              <code className="small">{s.at}</code> {show(s.value)} {UNIT[s.unit] ?? s.unit}{" "}
              <span className="quiet small">
                {s.means}; used by {s.used_by.join(", ")}
                {s.reference ? `; compared with ${s.reference}` : ""}
              </span>
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}

export function RulesSection({ part, dk }: { part: string; dk: DomainKnowledge }) {
  const mine = dk.rules.filter((r) => r.parts.includes(part));
  if (!mine.length) return null;
  return (
    <dl className="component-links">
      <div>
        <dt>Rules</dt>
        <dd>
          <ul className="intent-list">
            {mine.map((r) => (
              <li key={r.id} title={r.why}>
                {r.title}: {limit(r)} <span className="quiet small">{r.why}</span>
              </li>
            ))}
          </ul>
        </dd>
      </div>
    </dl>
  );
}
