// Mirrors edp_contracts (geometry, design_graph) and edp_orchestrator.server responses.

export type Locator = {
  file_id: string;
  version: string;
  view: string | null;
  layer: string | null;
  handle: string | null;
  bbox: [number, number, number, number] | null;
  confidence: number;
};

export type Entity = {
  kind: "line" | "arc" | "circle" | "spline" | "text" | "dimension";
  locator: Locator;
  data: Record<string, any>;
};

export type TitleField = { value: string | null; locator: Locator } | null;

export type Hole3D = {
  diameter: number;
  axis_origin: [number, number, number];
  axis_direction: [number, number, number];
  locators: Locator[];
};

export type Solid = {
  locator: Locator;
  bbox: [number, number, number, number, number, number];
  volume: number | null;
  faces: Record<string, number>;
  edges: number | null;
  holes: Hole3D[];
  watertight: boolean | null;
  through_holes_hint: number | null;
  lossy: boolean;
};

export type Geometry = {
  views: string[];
  units: string | null;
  scale: string | null;
  entities: Entity[];
  title_block: Record<string, TitleField> | null;
  solids?: Solid[];
};

export type DesignNode = {
  id: string;
  kind: "feature" | "parameter" | "tolerance" | "datum" | "material" | "requirement";
  feature_type: string | null;
  attributes: Record<string, any>;
  sources: Locator[];
};

// Reading review: a feature added, removed or changed to another type (edp_kit.readings), drawing units.
export type FeatureEdit =
  | { action: "add"; type: string; values: Record<string, number>; handles: string[] }
  | { action: "remove"; id: string }
  | { action: "retype"; id: string; type: string; values: Record<string, number> };

export type DesignGraph = {
  nodes: DesignNode[];
  edges: { source: string; target: string; relation: string }[];
};

export type Flag = {
  code: string;
  message: string;
  target: Locator | null;
  severity: "info" | "review" | "block";
};

export type BlockResultRecord = { block: string; status: string; metrics: Record<string, any>; flags: Flag[] };

export type RunView = {
  status: {
    run_id: string;
    state: "completed" | "awaiting_review" | "stopped" | "rejected" | "unknown";
    next: string[];
    results: BlockResultRecord[];
    error: string | null;
    reviews?: { block: string; decision: string; reviewer: string; at: string }[];
  };
  running: boolean;
  upload: { file_id: string; dataset_id: string; commit: string; kind: string; filename: string } | null;
  artifacts: { id: string; block: string; kind: string; uri: string }[];
  domain_pack: string | null;
  parent: string | null;
  overrides: Record<string, number>;
  // Floor-plan runs (OD-79): the design-chat turn that started the run, and the pipeline.
  design?: DesignInfo | null;
  pipeline?: string;
};

// Blocks 4 to 8 (cad_script, margins, solver_runs, report in edp_contracts.artifacts).
export type ScriptParameter = { name: string; value: number | string; unit: string | null; comment: string | null; source: Locator };

export type CadScript = { language: string; code: string; parameters: ScriptParameter[] };

export type Margin = {
  load_case_id: string;
  allowable: number;
  computed: number;
  margin: number;
  solver_run_id: string;
  governing_location: Locator;
};

export type Margins = { margins: Margin[] };

export type SolverRun = {
  solver_run_id: string;
  solver: string;
  load_case_id: string;
  illustrative_load: boolean;
  material: { grade: string; fy_MPa: number; gamma_M0: number; E_MPa: number };
  total_force_N: number;
  max_von_mises_MPa: number;
  max_point_mm: [number, number, number];
  max_displacement_mm: number;
  allowable_MPa: number;
  seconds: number;
};

export type SolverRuns = {
  domain_pack: string;
  mesh: { elements: number; nodes: number; size_max_mm: number; size_min_mm: number; min_scaled_jacobian: number | null };
  runs: SolverRun[];
};

export type ReportSection = { key: string; text: string; claim_ids: string[] };

export type Report = {
  run_id: string;
  sections: ReportSection[];
  claims: { id: string; value: number; unit: string | null; run_store_ref: string }[];
};

export type BlockInfo = { name: string; version: string; real: boolean; pipeline?: string };

export type RunEvent = { seq: number; subject: string; payload: Record<string, any> };

export type BlockState = "waiting" | "running" | "done" | "review" | "failed";

export type Evidence = {
  part_number: string;
  revision: string | null;
  value: number;
  value_mm: number;
  agrees: boolean;
  same_part: boolean;
};

export type SimilarParts = {
  part: { revision_id: string; part_number: string; revision: string | null };
  similar: { revision_id: string; part_number: string; revision: string | null; score: number }[];
  corroborations: {
    parameter: string;
    name: string;
    value: number;
    status: "resolved" | "conflict" | "no_evidence";
    confidence: number;
    evidence: Evidence[];
  }[];
};

export type ChatStatus = { available: boolean; reason: string | null; model: string | null };

export type Citation = { id: string; text: string; handles: string[] };

export type CitedAnswer = {
  answer: string;
  from_facts: boolean;
  citations: Citation[];
  flags: Flag[];
  cost_usd: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  facts: number;
};

export type Spend = { spent_usd: number; calls: number };

export type RunSummary = {
  run_id: string;
  filename: string;
  kind: string;
  data_class: string;
  state: string;
  running: boolean;
  started: number;
  parent: string | null;
  overrides: Record<string, number>;
};

export type Mesh = {
  positions: number[];
  indices: number[];
  faces: { handle: string | null; start: number; count: number }[];
  bbox: [number, number, number, number, number, number];
};

// Block 7 (edp_contracts.artifacts.envelope, schema v0.1).
export type DesignVariable = { name: string; unit: string; low: number; high: number; nominal: number; source: Locator | null };

export type DoEPoint = {
  inputs: Record<string, number>;
  outputs: Record<string, number>;
  solver_run_id: string;
  role: "train" | "holdout" | "spot_check";
  model_version: string;
  seconds: number | null;
};

export type SurrogateFit = {
  method: string;
  target: string;
  train_points: number;
  holdout_points: number;
  holdout_error: number | null;
  holdout_error_definition: string;
  interval_level: number;
  interval_coverage: number | null;
  registry_uri: string | null;
  training_data_version: string;
};

export type Sensitivity = {
  method: string;
  output: string;
  first_order: Record<string, number>;
  total_order: Record<string, number>;
  samples: number;
};

export type EnvelopePoint = {
  inputs: Record<string, number>;
  predicted_margin: number;
  margin_low: number;
  margin_high: number;
  capacity: Record<string, number>;
};

export type Boundary = {
  variable: string;
  threshold: number;
  value: number | null;
  value_low: number | null;
  value_high: number | null;
  note: string;
};

export type Envelope = {
  load_case_id: string;
  load_case_row: Locator;
  illustrative_load: boolean;
  quantity: string;
  variables: DesignVariable[];
  doe_method: string;
  points: DoEPoint[];
  surrogate: SurrogateFit | null;
  sensitivity: Sensitivity | null;
  curve: EnvelopePoint[];
  boundaries: Boundary[];
  assumptions: string[];
};

export type Envelopes = { schema_version: string; envelopes: Envelope[] };

// Element-level lineage export (edp_catalogue.lineage, GET /api/runs/{id}/lineage).
export type LineageRecord = {
  run_id: string;
  item_id: string;
  item_kind: string;
  label: string;
  pointer: string;
  artifact_kind: string;
  artifact_uri: string;
  block: string;
  block_version: string | null;
  block_status: string | null;
  sources: Locator[];
  source_level: "element" | "inherited" | "artifact";
  model_calls: { purpose: string | null; model: string | null; prompt_version: string | null; data_class: string | null }[];
  review: { decision: string; reviewer: string | null; at: string | null } | null;
  run_store_ref?: string;
};

// GET /api/runs/{id}/signed: the locked signed copy of a report (deck slide 77; OD-77, OD-40).
export type HashedFile = { uri: string; sha256: string };
export type SignedRecord = {
  manifest_uri: string;
  manifest_sha256: string;
  manifest: {
    manifest_version: string;
    run_id: string;
    block: string;
    reviewer: string;
    signed_at: string;
    status_line: string;
    report: HashedFile;
    docx: HashedFile;
    pdf: HashedFile;
    cited_inputs: { kind: string | null; uri: string; sha256: string | null; note: string | null }[];
  };
};

// GET /api/runs/{id}/signed/verify: every hash of the signed copy recomputed.
export type SignedVerification = {
  run_id: string;
  signed: boolean;
  intact: boolean;
  manifest_sha256: string | null;
  checks: { item: string; uri: string | null; expected: string | null; actual: string | null; ok: boolean }[];
  problems: string[];
};

// GET /api/review-queue
export type QueueItem = {
  run_id: string;
  filename: string;
  block: string;
  flags: { code: string; message: string; severity: string }[];
  started: number;
  parent: string | null;
  overrides: Record<string, number>;
};

// Floor plans (OD-79): contracts/schemas floor_plan, millimetres, x east, y north.
export type Point = [number, number];

export type PlanLevel = { index: number; name: string; elevation: number; height: number };

export type PlanWall = {
  id: string;
  level: number;
  start: Point;
  end: Point;
  thickness: number;
  height: number;
  exterior: boolean;
  spaces: string[];
};

export type PlanOpening = {
  id: string;
  level: number;
  wall: string;
  kind: "door" | "entrance" | "window";
  offset: number;
  width: number;
  height: number;
  sill: number;
  connects: string[];
};

export type PlanRoom = {
  id: string;
  level: number;
  name: string;
  type: string;
  polygon: Point[];
  area_m2: number;
  target_area_m2: number | null;
  sources: Locator[];
};

export type FloorPlan = {
  name: string;
  units: "mm";
  footprint: [number, number];
  levels: PlanLevel[];
  walls: PlanWall[];
  openings: PlanOpening[];
  rooms: PlanRoom[];
  brief_uri: string | null;
  drawing_handles: Record<string, string[]>;
};

// Stage D1 (OD-84): contracts/schemas building_graph. The plan's components, their containment tree (parent)
// and the links between them.
export type ComponentKind = "building" | "outside" | "level" | "room" | "wall" | "wall_segment" | "opening" | "slab";
export type Relation =
  | "contains"
  | "bounds"
  | "hosts"
  | "connects"
  | "lights"
  | "adjoins"
  | "opens_to"
  | "joins"
  | "rests_on"
  | "covers"
  | "rises_to";

export type BuildingComponent = {
  id: string;
  kind: ComponentKind;
  name: string;
  level: number | null;
  parent: string | null;
  element: string | null;
  attributes: Record<string, unknown>;
  sources: Locator[];
};

export type BuildingLink = { source: string; target: string; relation: Relation; attributes: Record<string, unknown> };

export type BuildingGraph = {
  plan_uri: string | null;
  components: BuildingComponent[];
  links: BuildingLink[];
  issues: { code: string; component: string; message: string }[];
};

export type DesignInfo = {
  title: string;
  request: string;
  reply: string;
  changes: string[];
  assumptions: string[];
  brief_uri: string;
};

export type DesignChatReply = {
  reply: string;
  run_id: string | null;
  changes: string[];
  questions: string[];
  assumptions: string[];
  problems: string[];
  cost_usd: number;
};

// Floor-plan checks (phase B, OD-79): contracts/schemas plan_checks and slab_checks.
export type RuleResult = {
  rule: string;
  element: string;
  title: string;
  value: number | null;
  limit: number | null;
  unit: string | null;
  passed: boolean;
  message: string;
};

export type PlanChecks = { pack: string; illustrative: boolean; results: RuleResult[]; passed: number; failed: number };

export type SlabPanel = {
  id: string;
  room: string;
  room_name: string;
  level: number;
  span_x_mm: number;
  span_y_mm: number;
  thickness_mm: number;
  load_kN_m2: number;
  deflection_mm: number;
  navier_mm: number;
  limit_mm: number;
  margin: number;
  method: "calculix" | "navier";
};

export type SlabChecks = { pack: string; illustrative: boolean; panels: SlabPanel[]; skipped: string[] };
