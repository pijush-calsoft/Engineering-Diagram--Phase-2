import { type PointerEvent, useMemo, useState } from "react";
import type { DoEPoint, Envelope } from "../types";

// Block 7's failure envelope in the design check (plan Phase 5 Surrogate tasks 1 to 4, Phase 6 console
// "margins and envelope"; AC-P6-07): the surrogate's predicted margin against the design variable with
// its prediction band, the threshold at 1.0, the DoE points the solver ran (training, hold-out, spot
// checks), the boundary with its band, and this run's own thickness. Below it: hold-out error against
// the AC-P5-02 target, interval coverage with its count, and the Sobol indices.

/** AC-P5-02: surrogate error on held-out DoE points at most 5 % (plan Phase 5 exit criteria). */
const HOLDOUT_TARGET = 0.05;

const ROLE_TEXT: Record<DoEPoint["role"], string> = {
  train: "Training run",
  holdout: "Hold-out run",
  spot_check: "Spot check",
};

// Plot box in viewBox units; the SVG scales to the panel's width.
const W = 320;
const H = 210;
const PAD = { left: 34, right: 12, top: 18, bottom: 30 };
const X0 = PAD.left;
const X1 = W - PAD.right;
const Y0 = H - PAD.bottom;
const Y1 = PAD.top;

function sig(v: number): string {
  if (v === 0 || !Number.isFinite(v)) return String(v);
  return Number(v.toPrecision(3)).toString();
}

function pct(v: number): string {
  return `${(v * 100).toFixed(1)} %`;
}

/** Round tick values covering [lo, hi], at most about six of them. */
function ticks(lo: number, hi: number, most = 6): number[] {
  const span = hi - lo;
  if (!(span > 0)) return [lo];
  const raw = span / most;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? 10 * mag;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(Number(v.toPrecision(12)));
  return out;
}

function Marker({ role, x, y }: { role: DoEPoint["role"]; x: number; y: number }) {
  if (role === "holdout") return <rect className="env-pt env-holdout" x={x - 4} y={y - 4} width={8} height={8} rx={1} />;
  if (role === "spot_check")
    return <path className="env-pt env-spot" d={`M${x} ${y - 5.5}L${x + 5.5} ${y}L${x} ${y + 5.5}L${x - 5.5} ${y}Z`} />;
  return <circle className="env-pt env-train" cx={x} cy={y} r={4} />;
}

type Hover = { kind: "curve"; i: number } | { kind: "point"; i: number } | null;

type Props = {
  envelope: Envelope;
  /** The run's own value of the design variable (drawing value or override). */
  runValue: number | null;
  /** The run's own solver margin for this load case (block 6), when known. */
  runMargin: number | null;
};

export function EnvelopeView({ envelope, runValue, runMargin }: Props) {
  const variable = envelope.variables[0];
  const name = variable?.name ?? "thickness";
  const unit = variable?.unit ?? "mm";
  const boundary = envelope.boundaries.find((b) => b.variable === name) ?? envelope.boundaries[0];
  const threshold = boundary?.threshold ?? 1;
  const [hover, setHover] = useState<Hover>(null);

  const points = useMemo(
    () => envelope.points.filter((p) => Number.isFinite(p.inputs[name]) && Number.isFinite(p.outputs.margin)),
    [envelope.points, name],
  );
  const curve = useMemo(
    () => envelope.curve.filter((c) => Number.isFinite(c.inputs[name])).sort((a, b) => a.inputs[name] - b.inputs[name]),
    [envelope.curve, name],
  );

  const xs = [...curve.map((c) => c.inputs[name]), ...points.map((p) => p.inputs[name])];
  const lo = variable?.low ?? Math.min(...xs);
  const hi = variable?.high ?? Math.max(...xs);
  const ys = [threshold, ...curve.map((c) => c.margin_high), ...points.map((p) => p.outputs.margin), runMargin ?? 0];
  const yTicks = ticks(0, Math.max(...ys) * 1.05, 5);
  const yMax = Math.max(yTicks[yTicks.length - 1], Math.max(...ys) * 1.05);
  const xTicks = ticks(lo, hi, 6);
  const sx = (v: number) => X0 + ((v - lo) / (hi - lo || 1)) * (X1 - X0);
  const sy = (v: number) => Y0 - (Math.max(0, v) / yMax) * (Y0 - Y1);
  const inRange = (v: number | null | undefined): v is number => v !== null && v !== undefined && v >= lo && v <= hi;

  const line = curve.map((c, i) => `${i ? "L" : "M"}${sx(c.inputs[name]).toFixed(2)} ${sy(c.predicted_margin).toFixed(2)}`).join("");
  const band =
    curve.map((c, i) => `${i ? "L" : "M"}${sx(c.inputs[name]).toFixed(2)} ${sy(c.margin_high).toFixed(2)}`).join("") +
    [...curve]
      .reverse()
      .map((c) => `L${sx(c.inputs[name]).toFixed(2)} ${sy(c.margin_low).toFixed(2)}`)
      .join("") +
    "Z";

  const checks = points.filter((p) => p.role !== "train");
  const fit = envelope.surrogate;
  const inside = fit?.interval_coverage != null ? Math.round(fit.interval_coverage * checks.length) : null;
  const above = fit?.holdout_error != null && fit.holdout_error > HOLDOUT_TARGET;
  const sens = envelope.sensitivity;
  const runX = inRange(runValue) ? sx(runValue) : null;
  const bX = inRange(boundary?.value) ? sx(boundary!.value!) : null;
  const near = runX !== null && bX !== null && Math.abs(runX - bX) < 64;

  // Crosshair: the pointer's x snaps to the nearest curve sample.
  const onMove = (e: PointerEvent<SVGRectElement>) => {
    if (!curve.length) return;
    const r = e.currentTarget.getBoundingClientRect();
    const v = lo + ((e.clientX - r.left) / r.width) * (hi - lo);
    let best = 0;
    curve.forEach((c, i) => {
      if (Math.abs(c.inputs[name] - v) < Math.abs(curve[best].inputs[name] - v)) best = i;
    });
    setHover({ kind: "curve", i: best });
  };

  let tip: { x: number; y: number; value: string; lines: string[] } | null = null;
  if (hover?.kind === "curve" && curve[hover.i]) {
    const c = curve[hover.i];
    tip = {
      x: sx(c.inputs[name]),
      y: sy(c.predicted_margin),
      value: `${sig(c.predicted_margin)} predicted margin`,
      lines: [`band ${sig(c.margin_low)} to ${sig(c.margin_high)}`, `${name} ${sig(c.inputs[name])} ${unit}`],
    };
  } else if (hover?.kind === "point" && points[hover.i]) {
    const p = points[hover.i];
    const pred = p.outputs.predicted_margin;
    tip = {
      x: sx(p.inputs[name]),
      y: sy(p.outputs.margin),
      value: `${sig(p.outputs.margin)} solver margin`,
      lines: [
        ROLE_TEXT[p.role],
        ...(pred !== undefined ? [`predicted ${sig(pred)}`] : []),
        `${name} ${sig(p.inputs[name])} ${unit}`,
      ],
    };
  }

  const summary =
    `Predicted margin against ${name} from ${sig(lo)} to ${sig(hi)} ${unit} for ${envelope.load_case_id}` +
    (boundary?.value != null ? `; it reaches ${sig(threshold)} at ${sig(boundary.value)} ${unit}.` : ".");

  return (
    <div className="envelope">
      <h3>
        {envelope.load_case_id}
        {envelope.illustrative_load && (
          <span className="badge badge-changed" title="An illustrative load, not a design value (OD-56)">
            illustrative load
          </span>
        )}
      </h3>

      <dl className="env-figures">
        <div>
          <dt>Boundary</dt>
          <dd>
            {boundary?.value != null ? (
              <>
                <strong>
                  {sig(boundary.value)} {unit}
                </strong>
                {boundary.value_low != null && boundary.value_high != null && (
                  <span className="env-sub">
                    band {sig(boundary.value_low)} to {sig(boundary.value_high)}
                  </span>
                )}
              </>
            ) : (
              <span className="env-sub">{boundary?.note || "not crossed in the range"}</span>
            )}
          </dd>
        </div>
        <div>
          <dt>Hold-out error</dt>
          <dd className={above ? "env-over" : undefined}>
            <strong>{fit?.holdout_error != null ? pct(fit.holdout_error) : "not measured"}</strong>
            <span className="env-sub">
              target ≤ {HOLDOUT_TARGET * 100} %{above ? ", above it" : fit?.holdout_error != null ? ", met" : ""}
            </span>
          </dd>
        </div>
        <div>
          <dt>Coverage</dt>
          <dd>
            <strong>{fit?.interval_coverage != null ? `${Math.round(fit.interval_coverage * 100)} %` : "not measured"}</strong>
            {inside !== null && (
              <span className="env-sub">
                {inside} of {checks.length} checks inside the {Math.round((fit?.interval_level ?? 0.9) * 100)} % band
              </span>
            )}
          </dd>
        </div>
      </dl>

      <div className="env-chart">
        <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={summary}>
          <g className="env-grid">
            {yTicks.map((t) => (
              <g key={`y${t}`}>
                <line x1={X0} x2={X1} y1={sy(t)} y2={sy(t)} />
                <text x={X0 - 5} y={sy(t)} className="env-tick" textAnchor="end" dominantBaseline="central">
                  {t}
                </text>
              </g>
            ))}
            {xTicks.map((t) => (
              <text key={`x${t}`} x={sx(t)} y={Y0 + 12} className="env-tick" textAnchor="middle">
                {t}
              </text>
            ))}
            <line className="env-axis" x1={X0} x2={X1} y1={Y0} y2={Y0} />
            <text x={(X0 + X1) / 2} y={H - 3} className="env-axis-label" textAnchor="middle">
              {name} ({unit})
            </text>
          </g>

          {boundary?.value_low != null && boundary.value_high != null && (
            <rect
              className="env-boundary-band"
              x={sx(Math.max(lo, boundary.value_low))}
              width={Math.max(0, sx(Math.min(hi, boundary.value_high)) - sx(Math.max(lo, boundary.value_low)))}
              y={Y1}
              height={Y0 - Y1}
            />
          )}
          {bX !== null && (
            <g className="env-boundary">
              <line x1={bX} x2={bX} y1={Y1} y2={Y0} />
              <text x={bX + 3} y={near ? Y1 + 20 : Y1 + 8} dominantBaseline="central">
                boundary {sig(boundary!.value!)}
              </text>
            </g>
          )}

          <path className="env-band" d={band} />
          <line className="env-threshold" x1={X0} x2={X1} y1={sy(threshold)} y2={sy(threshold)} />
          <text className="env-threshold-label" x={X0 + 3} y={sy(threshold) - 5}>
            margin {sig(threshold)}
          </text>
          <path className="env-line" d={line} />

          {runX !== null && (
            <g className="env-run">
              <line x1={runX} x2={runX} y1={Y1} y2={Y0} />
              <text x={runX + 3} y={Y1 + 8} dominantBaseline="central">
                this run {sig(runValue!)}
              </text>
              {runMargin !== null && <circle cx={runX} cy={sy(runMargin)} r={4.5} />}
            </g>
          )}

          {points.map((p, i) => (
            <Marker key={p.solver_run_id + i} role={p.role} x={sx(p.inputs[name])} y={sy(p.outputs.margin)} />
          ))}

          {tip && hover?.kind === "curve" && (
            <g className="env-cross">
              <line x1={tip.x} x2={tip.x} y1={Y1} y2={Y0} />
              <circle cx={tip.x} cy={tip.y} r={4} />
            </g>
          )}

          {/* Hover layer: the plot takes the crosshair; each point has a 24-unit target of its own. */}
          <rect
            className="env-hit"
            x={X0}
            y={Y1}
            width={X1 - X0}
            height={Y0 - Y1}
            onPointerMove={onMove}
            onPointerLeave={() => setHover(null)}
          />
          {points.map((p, i) => (
            <circle
              key={`hit${i}`}
              className="env-hit"
              cx={sx(p.inputs[name])}
              cy={sy(p.outputs.margin)}
              r={12}
              tabIndex={0}
              aria-label={`${ROLE_TEXT[p.role]} at ${sig(p.inputs[name])} ${unit}: solver margin ${sig(p.outputs.margin)}`}
              onPointerEnter={() => setHover({ kind: "point", i })}
              onPointerLeave={() => setHover(null)}
              onFocus={() => setHover({ kind: "point", i })}
              onBlur={() => setHover(null)}
            />
          ))}
        </svg>
        {tip && (
          <div
            className="env-tip"
            role="status"
            style={{
              left: `${(tip.x / W) * 100}%`,
              top: `${(tip.y / H) * 100}%`,
              transform: `translate(${tip.x > W / 2 ? "calc(-100% - 10px)" : "10px"}, -50%)`,
            }}
          >
            <strong>{tip.value}</strong>
            {tip.lines.map((l) => (
              <span key={l}>{l}</span>
            ))}
          </div>
        )}
      </div>

      <ul className="env-legend" aria-label="Legend">
        <li>
          <svg viewBox="0 0 18 10" aria-hidden="true">
            <rect className="env-band" x="0" y="1" width="18" height="8" />
            <line className="env-line" x1="0" x2="18" y1="5" y2="5" />
          </svg>
          predicted margin, {Math.round((fit?.interval_level ?? 0.9) * 100)} % band
        </li>
        <li>
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <Marker role="train" x={6} y={6} />
          </svg>
          training
        </li>
        <li>
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <Marker role="holdout" x={6} y={6} />
          </svg>
          hold-out
        </li>
        <li>
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <Marker role="spot_check" x={6} y={6} />
          </svg>
          spot check
        </li>
        <li>
          <svg viewBox="0 0 18 10" aria-hidden="true">
            <line className="env-threshold" x1="0" x2="18" y1="5" y2="5" />
          </svg>
          threshold
        </li>
        <li>
          <svg viewBox="0 0 12 10" aria-hidden="true">
            <rect className="env-boundary-band" x="0" y="0" width="12" height="10" />
            <line className="env-boundary-line" x1="6" x2="6" y1="0" y2="10" />
          </svg>
          boundary and its band
        </li>
        {runX !== null && (
          <li>
            <svg viewBox="0 0 12 12" aria-hidden="true">
              <line className="env-run-line" x1="6" x2="6" y1="0" y2="12" />
              {runMargin !== null && <circle className="env-run-dot" cx="6" cy="6" r="3.5" />}
            </svg>
            this run{runMargin !== null ? ", its solver margin" : ""}
          </li>
        )}
      </ul>

      {sens && (
        <table className="env-sobol">
          <caption>
            Sensitivity of the {sens.output} (Sobol, {sens.samples.toLocaleString()} samples)
          </caption>
          <thead>
            <tr>
              <th scope="col">Input</th>
              <th scope="col">First order S1</th>
              <th scope="col">Total ST</th>
            </tr>
          </thead>
          <tbody>
            {Object.keys(sens.total_order).map((k) => (
              <tr key={k}>
                <th scope="row">{k.replace(/_/g, " ")}</th>
                <td>{sens.first_order[k] !== undefined ? sens.first_order[k].toFixed(2) : "–"}</td>
                <td>{sens.total_order[k].toFixed(2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <details>
        <summary>Table of the solver runs ({points.length})</summary>
        <div className="table-scroll">
          <table className="env-table">
            <thead>
              <tr>
                <th scope="col">Role</th>
                <th scope="col">
                  {name} ({unit})
                </th>
                <th scope="col">Solver margin</th>
                <th scope="col">Predicted</th>
              </tr>
            </thead>
            <tbody>
              {[...points]
                .sort((a, b) => a.inputs[name] - b.inputs[name])
                .map((p, i) => (
                  <tr key={i}>
                    <td>{ROLE_TEXT[p.role]}</td>
                    <td>{sig(p.inputs[name])}</td>
                    <td>{sig(p.outputs.margin)}</td>
                    <td>{p.outputs.predicted_margin !== undefined ? sig(p.outputs.predicted_margin) : "–"}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </details>
      <details>
        <summary>How the envelope was made</summary>
        <dl className="facts env-method">
          <dt>Design of experiments</dt>
          <dd>{envelope.doe_method || "not recorded"}</dd>
          {fit && (
            <>
              <dt>Surrogate</dt>
              <dd>
                {fit.method}; {fit.train_points} training and {fit.holdout_points} hold-out runs
              </dd>
              <dt>Hold-out error</dt>
              <dd>{fit.holdout_error_definition || "definition not recorded"}</dd>
              {fit.registry_uri && (
                <>
                  <dt>Registered as</dt>
                  <dd>
                    <code>{fit.registry_uri}</code>
                  </dd>
                </>
              )}
            </>
          )}
        </dl>
        {envelope.assumptions.length > 0 && (
          <ul className="env-assumptions">
            {envelope.assumptions.map((a) => (
              <li key={a}>{a}</li>
            ))}
          </ul>
        )}
      </details>
    </div>
  );
}
