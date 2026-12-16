import { useState } from "react";
import type { RequirementResult, Verification } from "../types";

// Stage D6 (OD-89): whether the plan meets the pack's requirements on this run's own evidence, and whether
// the run's results agree with one another.

const VERDICT_TEXT: Record<RequirementResult["verdict"], string> = {
  met: "Met",
  not_met: "Not met",
  not_evidenced: "Checked elsewhere",
  not_applicable: "Not applicable",
};

const EVIDENCE_TEXT: Record<string, string> = {
  rule: "rule result",
  slab: "slab panel",
  load_balance: "load balance",
  flow_issue: "load path and routes",
  sequence_issue: "build order",
  intent_change: "design intent",
  relation: "rule base relation",
  knowledge_issue: "rule base",
  cross_check: "cross-check",
};

function Requirement({ r }: { r: RequirementResult }) {
  const [open, setOpen] = useState(false);
  const failed = r.evidence.filter((e) => !e.passed);
  const shown = open ? r.evidence : failed.slice(0, 3);
  return (
    <li className={`requirement verdict-${r.verdict}`}>
      <button className="requirement-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="requirement-id">{r.id}</span>
        <span className="requirement-statement">
          {r.statement}
          {r.level === "should" && <span className="quiet small"> (should)</span>}
        </span>
        <span className={`verdict verdict-${r.verdict}`}>{VERDICT_TEXT[r.verdict]}</span>
      </button>
      {r.note && <p className="quiet small">{r.note}</p>}
      {r.evidence.length > 0 && !open && failed.length === 0 && (
        <p className="quiet small">
          {r.evidence.length} {r.evidence.length === 1 ? "piece" : "pieces"} of evidence, all passing.
        </p>
      )}
      {shown.length > 0 && (
        <ul className="evidence">
          {shown.map((e, i) => (
            <li key={i} className={e.passed ? "" : "fails"}>
              <span className="quiet small">{EVIDENCE_TEXT[e.kind] ?? e.kind}</span> {e.message || e.ref}
            </li>
          ))}
        </ul>
      )}
      {open && r.tests.length > 0 && (
        <p className="quiet small">
          Verified by {r.tests.length} {r.tests.length === 1 ? "test" : "tests"}: {r.tests.map((t) => t.split("::")[1].replace(/^test_/, "").replace(/_/g, " ")).join("; ")}.
        </p>
      )}
    </li>
  );
}

export function VerificationSection({ v }: { v: Verification }) {
  const s = v.summary;
  const crossFailed = v.cross_checks.filter((c) => c.passed === false);
  return (
    <div className="plan-verification">
      <h3>
        Requirements: {s.met ?? 0} met, {s.not_met ?? 0} not met
        {(s.not_evidenced ?? 0) + (s.not_applicable ?? 0) > 0 && <span className="quiet small"> ({(s.not_evidenced ?? 0) + (s.not_applicable ?? 0)} checked elsewhere or not applicable)</span>}
      </h3>
      <ul className="requirements">
        {v.requirements.map((r) => (
          <Requirement key={r.id} r={r} />
        ))}
      </ul>
      <h3>
        Cross-checks: {s.cross_checks_passed ?? 0} of {s.cross_checks ?? 0} agree
        {crossFailed.length > 0 && <span className="fails"> , {crossFailed.length} disagree</span>}
      </h3>
      <ul className="cross-checks">
        {v.cross_checks.map((c) => (
          <li key={c.id} className={c.passed === false ? "fails" : c.passed == null ? "quiet" : ""} title={c.detail}>
            <span className="cross-mark" aria-hidden>
              {c.passed === true ? "✓" : c.passed === false ? "✗" : "–"}
            </span>{" "}
            {c.statement}
            {c.passed === null ? <span className="quiet small"> (not run: {c.detail})</span> : c.passed === false ? <span className="small"> ({c.detail})</span> : <span className="quiet small"> ({c.checked} compared)</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}
