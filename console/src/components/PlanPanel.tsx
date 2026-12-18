import { useEffect, useState } from "react";
import { api } from "../api";
import type { Flag, FloorPlan, PlanChecks, RunView, SignedRecord, SlabChecks, Verification } from "../types";
import { VerificationSection } from "./VerificationView";

// Plan tab (OD-79): the current review stop (design, rule checks, slab checks, or the report's sign-off),
// the rule results, the slab panels, the room schedule and totals, and the downloads. Sizes, rules and
// loads come from illustrative pack settings (OD-80, OD-81).

type Props = {
  runId: string;
  view: RunView | null;
  plan: FloorPlan | null;
  selected: string | null;
  onSelect: (roomId: string | null) => void;
  onReview: (decision: "approve" | "reject", reviewer: string) => void;
};

type Quantities = {
  total_gross_area_m2: number;
  total_net_area_m2: number;
  levels: { level: number; name: string; doors: number; windows: number; glazing_m2: number; exterior_wall_m: number; interior_wall_m: number }[];
};

const FLAG_TEXT: Record<string, string> = {
  DESIGN_ASSUMPTION: "Assumed by the design chat",
  TARGET_AREA_NOT_MET: "Below the area asked for",
  ROOM_SIZE_ADJUSTED: "Size changed by the layout",
  ROW_DEPTH_ADJUSTED: "Room depth changed by the layout",
  UNASSIGNED_SPACE: "Space with no room",
  RULE_FAILED: "Rule not met",
  DEFLECTION_OVER_LIMIT: "Slab deflects too much",
  SOLVER_UNAVAILABLE: "Solver not found",
  SIGN_OFF_REQUIRED: "Report needs sign-off",
  ENTRANCE_INTO_ROOM: "Entrance into a room",
  WINDOW_DROPPED: "Window left out",
  HEIGHTS_ASSUMED: "Heights assumed",
  UNITS_INFERRED: "Units assumed",
  LABEL_NOT_IN_ROOM: "Room name outside a room",
  ROOMS_JOINED: "Two names in one space",
  UNNAMED_SPACE: "Space with no name",
  ROOM_NOT_RECTANGULAR: "Room not rectangular",
  ROOMS_OPEN: "Open-plan space shared",
  STAIR_FROM_MARKS: "Stair from UP / DN marks",
  INTENT_BROKEN: "Breaks what the earlier plan kept",
  INTENTS_NOT_MET: "Intents that do not hold",
  PREVIOUS_INTENT_UNREAD: "Earlier intent not read",
  PACK_INCONSISTENT: "Pack contradicts itself",
  KNOWLEDGE_NOTES: "Pack rule base notes",
  KNOWLEDGE_SKIPPED: "Pack rule base not read",
  CROSS_CHECK_FAILED: "Results disagree with one another",
  REQUIREMENTS_NOT_MET: "Requirements not met",
  REQUIREMENTS_SKIPPED: "Pack has no requirements",
};

const STOP_TEXT: Record<string, string> = {
  fp_design: "Review the design",
  fp_read: "Review the reading",
  fp_checks: "Review the rule checks",
  fp_structure: "Review the slab checks",
  fp_space: "Review the 3D findings",
  fp_verify: "Review the cross-checks",
  fp_report: "Sign off the report",
};

function fmt(v: number | null, unit: string | null): string {
  if (v == null) return "";
  const n = Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 1 ? v.toFixed(2) : v.toFixed(3);
  return unit === "m2" ? `${n} m²` : unit ? `${n} ${unit}` : n;
}

// "Stair (level 1): stair panels are not checked" (edp_floorplan.structure) -> "Stair (Level 1): stair panels".
function skippedText(note: string, plan: FloorPlan): string {
  const m = /^(.+) \(level (\d+)\): (.+) panels are not checked$/.exec(note);
  if (!m) return note;
  const level = plan.levels.find((l) => l.index === Number(m[2]))?.name ?? `level ${m[2]}`;
  return `${m[1]} (${level}): ${m[3]} panels`;
}

export function PlanPanel({ runId, view, plan, selected, onSelect, onReview }: Props) {
  const [reviewer, setReviewer] = useState("");
  const [checks, setChecks] = useState<PlanChecks | null>(null);
  const [slabs, setSlabs] = useState<SlabChecks | null>(null);
  const [verification, setVerification] = useState<Verification | null>(null);
  const [signed, setSigned] = useState<SignedRecord | null>(null);
  const artifacts = view?.artifacts ?? [];
  const uriOf = (kind: string) => artifacts.find((a) => a.kind === kind && a.uri.startsWith("fabric://"))?.uri;
  const checksUri = uriOf("plan_checks");
  const slabsUri = uriOf("slab_checks");
  const verificationUri = uriOf("verification");
  const hasReport = !!uriOf("pdf");
  const state = view?.status.state;

  useEffect(() => {
    setChecks(null);
    if (checksUri) api.artifact<PlanChecks>(checksUri).then(setChecks).catch(() => undefined);
  }, [checksUri]);
  useEffect(() => {
    setSlabs(null);
    if (slabsUri) api.artifact<SlabChecks>(slabsUri).then(setSlabs).catch(() => undefined);
  }, [slabsUri]);
  useEffect(() => {
    setVerification(null);
    if (verificationUri) api.artifact<Verification>(verificationUri).then(setVerification).catch(() => undefined);
  }, [verificationUri]);
  useEffect(() => {
    setSigned(null);
    if (state === "completed" && hasReport) api.signed(runId).then(setSigned).catch(() => undefined);
  }, [runId, state, hasReport]);

  const results = view?.status.results ?? [];
  const design = results.find((r) => r.block === "fp_design" || r.block === "fp_read");
  const q = design?.metrics?.quantities as Quantities | undefined;
  const last = results.at(-1);
  // Each stop is decided by its own role (an architect reads, an engineer signs): start each one empty.
  const stopKey = state === "awaiting_review" ? `${runId}:${last?.block}` : undefined;
  useEffect(() => setReviewer(""), [stopKey]);
  const waiting = state === "awaiting_review" && !view?.running;
  const stopFlags: Flag[] = (last?.flags ?? []).filter((f) => f.severity !== "info");
  const signOff = stopFlags.some((f) => f.code === "SIGN_OFF_REQUIRED");
  const notes = results.flatMap((r) => r.flags).filter((f) => f.severity === "info");
  const failed = checks?.results.filter((r) => !r.passed) ?? [];
  const report = results.find((r) => r.block === "fp_report")?.metrics as { claims?: number; traced?: number } | undefined;

  if (!plan) {
    return <p className="quiet">{view?.running ? "Laying out the plan…" : "The plan appears here once it is laid out."}</p>;
  }
  return (
    <section className="plan-panel" aria-label="Floor plan">
      <h2>{plan.name}</h2>
      {view?.design && <p className="quiet">Asked for: “{view.design.request}”</p>}
      {view?.pipeline === "floor_plan_read" && <p className="quiet">Read from {view.upload?.filename}</p>}
      {view?.running && <p className="quiet">Working: {results.length} of 4 steps done…</p>}

      {waiting && last && (
        <div className="review" role="group" aria-label={STOP_TEXT[last.block] ?? "Review"}>
          <p>
            <strong>{STOP_TEXT[last.block] ?? "Review"}.</strong>{" "}
            {signOff
              ? "The report is a draft until an engineer signs it off; signing writes a locked copy."
              : `The run stopped on ${stopFlags.length} item${stopFlags.length === 1 ? "" : "s"} a person should check.`}
          </p>
          <ul className="flags">
            {stopFlags.map((f, i) => (
              <li key={i} className={`flag severity-${f.severity}`}>
                <span className="flag-code">{FLAG_TEXT[f.code] ?? f.code}</span>
                <span className="flag-message">{f.message}</span>
              </li>
            ))}
          </ul>
          <label>
            Reviewer (a role)
            <input value={reviewer} onChange={(e) => setReviewer(e.target.value)} placeholder={signOff ? "e.g. structural engineer" : "e.g. architect"} />
          </label>
          <div className="review-actions">
            <button disabled={!reviewer.trim()} onClick={() => onReview("approve", reviewer.trim())}>
              {signOff ? "Sign off" : "Accept and continue"}
            </button>
            <button className="secondary" disabled={!reviewer.trim()} onClick={() => onReview("reject", reviewer.trim())}>
              Reject
            </button>
          </div>
        </div>
      )}
      {state === "completed" && <p className="plan-state">{signed ? "Report signed off." : "Run completed."}</p>}
      {state === "rejected" && <p className="plan-state">Rejected.</p>}

      {(hasReport || signed) && (
        <div className="plan-downloads">
          <h3>Report</h3>
          {signed ? (
            <p>
              Signed by {signed.manifest.reviewer} on {signed.manifest.signed_at.slice(0, 10)}:{" "}
              <a className="download" href={api.signedPdfUrl(runId)}>
                PDF
              </a>{" "}
              <a className="download" href={api.signedDocxUrl(runId)}>
                DOCX
              </a>
              <br />
              <span className="quiet">SHA-256 of the manifest {signed.manifest_sha256.slice(0, 16)}…</span>
            </p>
          ) : (
            <p>
              Draft:{" "}
              <a className="download" href={api.reportPdfUrl(runId)}>
                PDF
              </a>{" "}
              <a className="download" href={api.reportUrl(runId)}>
                DOCX
              </a>
            </p>
          )}
          {typeof report?.claims === "number" && (
            <p className="quiet">
              {report.traced ?? 0} of {report.claims} figures traced to the run's results by the fact checker.
            </p>
          )}
        </div>
      )}

      {checks && (
        <div className="plan-checks">
          <h3>
            Room and layout rules: {checks.failed} fail, {checks.passed} pass
          </h3>
          {failed.length > 0 ? (
            <ul className="flags">
              {failed.map((r, i) => {
                // A failed rule names the room (or other element) it is about: selecting it shows that room on the plan.
                const room = plan?.rooms.some((x) => x.id === r.element) ? r.element : null;
                return (
                  <li key={i}>
                    <button
                      className={`flag severity-review ${room && selected === room ? "is-selected" : ""}`}
                      disabled={!room}
                      aria-pressed={!!room && selected === room}
                      onClick={() => room && onSelect(selected === room ? null : room)}
                    >
                      <span className="flag-code">{r.title}</span>
                      <span className="flag-message">
                        {r.message}
                        {r.why && <span className="quiet small"> Why: {r.why}.</span>}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="quiet">Every rule passes.</p>
          )}
        </div>
      )}

      {slabs && slabs.panels.length > 0 && (
        <table className="room-schedule">
          <caption>Slab deflection ({slabs.panels[0].method === "calculix" ? "CalculiX" : "thin-plate solution"})</caption>
          <thead>
            <tr>
              <th scope="col">Over</th>
              <th scope="col">mm</th>
              <th scope="col">Limit</th>
              <th scope="col">Margin</th>
            </tr>
          </thead>
          <tbody>
            {slabs.panels.map((p) => (
              <tr key={p.id} className={[selected === p.room ? "on" : "", p.margin < 1 ? "fails" : ""].join(" ")} onClick={() => onSelect(p.room)}>
                <th scope="row">
                  {p.room_name}
                  {p.level === plan.levels.length ? " (roof)" : ""}
                </th>
                <td>{fmt(p.deflection_mm, null)}</td>
                <td>{fmt(p.limit_mm, null)}</td>
                <td>{p.margin.toFixed(1)}</td>
              </tr>
            ))}
          </tbody>
          {slabs.skipped.length > 0 && (
            <tfoot>
              <tr>
                <td colSpan={4} className="quiet">
                  Not checked: {slabs.skipped.map((note) => skippedText(note, plan)).join("; ")}
                </td>
              </tr>
            </tfoot>
          )}
        </table>
      )}

      {verification && <VerificationSection v={verification} />}

      <table className="room-schedule">
        <caption>Room schedule</caption>
        <thead>
          <tr>
            <th scope="col">Room</th>
            <th scope="col">Level</th>
            <th scope="col">Area m²</th>
            <th scope="col">Asked m²</th>
          </tr>
        </thead>
        <tbody>
          {plan.rooms.map((r) => (
            <tr
              key={r.id}
              className={selected === r.id ? "on" : undefined}
              onClick={() => onSelect(selected === r.id ? null : r.id)}
              tabIndex={0}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") onSelect(selected === r.id ? null : r.id);
              }}
            >
              <th scope="row">{r.name}</th>
              <td>{plan.levels.find((l) => l.index === r.level)?.name ?? r.level}</td>
              <td>{r.area_m2.toFixed(1)}</td>
              <td>{r.target_area_m2 != null ? r.target_area_m2.toFixed(1) : "-"}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {q && (
        <dl className="plan-totals">
          <div>
            <dt>Footprint</dt>
            <dd>
              {(plan.footprint[0] / 1000).toFixed(2)} × {(plan.footprint[1] / 1000).toFixed(2)} m
              {plan.outline?.length ? `, ${plan.outline.length === 6 ? "L-shaped" : "corners left out"}` : ""}
            </dd>
          </div>
          <div>
            <dt>Gross floor area</dt>
            <dd>{q.total_gross_area_m2.toFixed(1)} m²</dd>
          </div>
          <div>
            <dt>Net room area</dt>
            <dd>{q.total_net_area_m2.toFixed(1)} m²</dd>
          </div>
          {q.levels.map((l) => (
            <div key={l.level}>
              <dt>{l.name}</dt>
              <dd>
                {l.doors} doors, {l.windows} windows ({l.glazing_m2.toFixed(1)} m² glass), walls {l.exterior_wall_m.toFixed(1)} m
                outside and {l.interior_wall_m.toFixed(1)} m inside
              </dd>
            </div>
          ))}
        </dl>
      )}

      <p>
        <a className="download" href={api.planDxfUrl(runId)} download>
          Download the drawing (DXF)
        </a>
      </p>
      {notes.length > 0 && (
        <ul className="plan-notes" aria-label="Notes">
          {notes.map((f, i) => (
            <li key={i}>{f.message}</li>
          ))}
        </ul>
      )}
    </section>
  );
}
