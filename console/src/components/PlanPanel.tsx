import { useState } from "react";
import { api } from "../api";
import type { Flag, FloorPlan, RunView } from "../types";

// Plan tab (OD-79): the design review stop, the room schedule with target and laid-out areas, the totals
// block fp_design measured, and the drawing download. Sizes come from illustrative pack settings (OD-80).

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
  STAIR_ADDED: "Stair added",
  STAIR_OPENING_NOT_MODELLED: "Stair opening not modelled",
  ILLUSTRATIVE_SETTINGS: "Illustrative settings",
  ENTRANCE_INTO_ROOM: "Entrance into a room",
  ENTRANCE_SIDE_MOVED: "Entrance moved",
  WINDOW_DROPPED: "Window left out",
  LAYOUT_IMPOSSIBLE: "Cannot be laid out",
};

export function PlanPanel({ runId, view, plan, selected, onSelect, onReview }: Props) {
  const [reviewer, setReviewer] = useState("");
  const result = view?.status.results.find((r) => r.block === "fp_design");
  const flags: Flag[] = result?.flags ?? [];
  const q = result?.metrics?.quantities as Quantities | undefined;
  const waiting = view?.status.state === "awaiting_review" && !view.running;
  const review = flags.filter((f) => f.severity !== "info");
  const notes = flags.filter((f) => f.severity === "info");

  if (!plan) {
    return <p className="quiet">{view?.running ? "Laying out the plan…" : "The plan appears here once it is laid out."}</p>;
  }
  return (
    <section className="plan-panel" aria-label="Floor plan">
      <h2>{plan.name}</h2>
      {view?.design && <p className="quiet">Asked for: “{view.design.request}”</p>}

      {waiting && (
        <div className="review" role="group" aria-label="Design review">
          <p>
            <strong>Review the design.</strong> The layout stopped because it carries {review.length} item
            {review.length === 1 ? "" : "s"} a person should check.
          </p>
          <label>
            Reviewer (a role)
            <input value={reviewer} onChange={(e) => setReviewer(e.target.value)} placeholder="e.g. architect" />
          </label>
          <div className="review-actions">
            <button disabled={!reviewer.trim()} onClick={() => onReview("approve", reviewer.trim())}>
              Accept design
            </button>
            <button className="secondary" disabled={!reviewer.trim()} onClick={() => onReview("reject", reviewer.trim())}>
              Reject
            </button>
          </div>
        </div>
      )}
      {view?.status.state === "completed" && <p className="plan-state">Design accepted.</p>}
      {view?.status.state === "rejected" && <p className="plan-state">Design rejected.</p>}

      {review.length > 0 && (
        <ul className="flags" aria-label="To check">
          {review.map((f, i) => (
            <li key={i} className={`flag severity-${f.severity}`}>
              <span className="flag-code">{FLAG_TEXT[f.code] ?? f.code}</span>
              <span className="flag-message">{f.message}</span>
            </li>
          ))}
        </ul>
      )}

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
