import type { BlockInfo, BlockState } from "../types";

// Pipeline progress (plan Phase 1 "pipeline map with live block status"). Drawn as a stepper:
// the blocks that are built come first and read as the live pipeline; planned (stub) blocks are
// grouped after them, muted, so a "Done" on a stub is never mistaken for real work.
export const BLOCK_META: Record<string, { title: string; output: string }> = {
  b1_parser: { title: "Drawing parser", output: "geometry" },
  b2_interpretation: { title: "Interpretation", output: "design graph" },
  b3_knowledge_graph: { title: "Knowledge graph", output: "similar parts" },
  b4_generation: { title: "Generation", output: "CAD script" },
  b5_opencad: { title: "OpenCAD adapters", output: "STEP" },
  b6_solvers: { title: "Solver connectors", output: "margins" },
  b7_surrogate: { title: "Surrogate", output: "failure envelope" },
  b8_report: { title: "Insight report", output: "report" },
  fp_design: { title: "Floor-plan layout", output: "plan, drawing and 3D model" },
  fp_read: { title: "Read the plan", output: "plan and 3D model" },
  fp_checks: { title: "Room and layout rules", output: "rule checks" },
  fp_structure: { title: "Slab check", output: "slab deflections" },
  fp_space: { title: "3D space (Pascal)", output: "stairs, headroom, rooms over rooms" },
  fp_verify: { title: "Verification", output: "requirements and cross-checks" },
  fp_report: { title: "Floor-plan report", output: "report" },
};

const STATE_TEXT: Record<BlockState, string> = {
  waiting: "Waiting",
  running: "Running",
  done: "Done",
  review: "Needs review",
  failed: "Failed",
};

type Step = { index: number; info: BlockInfo; state: BlockState; flags: number };

function StepIcon({ step }: { step: Step }) {
  if (step.state === "running") return <span className="step-icon spinner" aria-hidden="true" />;
  // A stub "completes" instantly; showing a tick would suggest real work, so stubs keep their number.
  const glyph = !step.info.real
    ? String(step.index)
    : step.state === "done" ? "✓" : step.state === "review" ? "!" : step.state === "failed" ? "×" : String(step.index);
  return (
    <span className="step-icon" aria-hidden="true">
      {glyph}
    </span>
  );
}

function StepItem({ step }: { step: Step }) {
  const meta = BLOCK_META[step.info.name] ?? { title: step.info.name, output: "" };
  const stub = !step.info.real;
  return (
    <li className={`step state-${step.state} ${stub ? "is-stub" : ""} ${step.flags > 0 ? "has-flags" : ""}`}>
      <div
        className="step-body"
        aria-label={`${step.index}. ${meta.title}: ${STATE_TEXT[step.state]}${step.flags ? `, ${step.flags} flags` : ""}`}
        title={`Produces ${meta.output}${stub ? " (planned: not built yet)" : ""}`}
      >
        <StepIcon step={step} />
        <span className="step-text">
          <span className="step-title">{meta.title}</span>
          <span className="step-state">
            {stub ? "Planned" : STATE_TEXT[step.state]}
            {step.flags > 0 && <span className="step-flags">{step.flags}</span>}
          </span>
        </span>
      </div>
    </li>
  );
}

type Props = { blocks: BlockInfo[]; states: Record<string, BlockState>; flags: Record<string, number> };

export function Pipeline({ blocks, states, flags }: Props) {
  const steps: Step[] = blocks.map((info, i) => ({
    index: i + 1,
    info,
    state: states[info.name] ?? "waiting",
    flags: flags[info.name] ?? 0,
  }));
  const built = steps.filter((s) => s.info.real);
  const planned = steps.filter((s) => !s.info.real);
  return (
    <nav className="pipeline" aria-label="Pipeline, in run order">
      <ol className="steps steps-built">
        {built.map((s) => (
          <StepItem key={s.info.name} step={s} />
        ))}
      </ol>
      {planned.length > 0 && (
        <div className="steps-planned">
          <span className="steps-planned-label">Planned, not built yet</span>
          <ol className="steps">
            {planned.map((s) => (
              <StepItem key={s.info.name} step={s} />
            ))}
          </ol>
        </div>
      )}
    </nav>
  );
}
