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
  /** Stage D10 (OD-93): the outline when a corner is left out (an L-shaped plan); empty for the rectangle. */
  outline?: Point[];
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

// Stage D2 (OD-85): contracts/schemas building_flows. The load path down to inferred members, walking routes
// from the entrance, and what depends on what.
export type MemberKind = "strip_foundation" | "pad_foundation" | "beam" | "column" | "lintel";

export type FlowMember = {
  id: string;
  kind: MemberKind;
  name: string;
  level: number | null;
  points: Point[];
  host: string | null;
  reason: string;
  attributes: Record<string, unknown>;
  sources: Locator[];
};

export type PanelLoad = {
  slab: string;
  room: string;
  span: "one_way" | "two_way" | "none";
  area_m2: number;
  q_kN_m2: number;
  load_kN: number;
  to: string;
};

export type ComponentLoad = { component: string; own_kN: number; received_kN: number; total_kN: number; kN_per_m: number | null };
export type LoadTransfer = { source: string; target: string; load_kN: number; how: string };
export type PlanRoute = { room: string; spaces: string[]; doors: string[]; distance_m: number; through_private: string[] };
export type DependencyKind = "geometry" | "load" | "support" | "circulation" | "daylight";
export type Dependency = { source: string; target: string; kind: DependencyKind; reason: string };

export type BuildingFlows = {
  plan_uri: string | null;
  graph_uri: string | null;
  members: FlowMember[];
  panels: PanelLoad[];
  loads: ComponentLoad[];
  transfers: LoadTransfer[];
  balance: { applied_kN: number; foundations_kN: number; ground_slab_kN: number; difference_kN: number };
  routes: PlanRoute[];
  door_use: Record<string, number>;
  dependencies: Dependency[];
  impact: Record<string, string[]>;
  issues: { code: string; component: string; message: string }[];
  assumptions: string[];
  sources: Locator[];
};

// Stage D3 (OD-86): contracts/schemas build_sequence. The build order with a rough schedule, and the design
// phases with the loops between them.
export type BuildTaskKind = "set_out" | "foundation" | "ground_slab" | "wall" | "column" | "beam" | "lintel" | "slab" | "opening" | "fit_out";
export type BuildAfter = { task: string; reason: string; kind: "support" | "convention"; lag_days: number };
export type BuildTask = {
  id: string;
  kind: BuildTaskKind;
  name: string;
  part: string | null;
  level: number | null;
  stage: string;
  step: number;
  after: BuildAfter[];
  quantity: number | null;
  unit: string | null;
  duration_days: number;
  start_day: number;
  finish_day: number;
  float_days: number;
  critical: boolean;
};
export type BuildStage = { id: string; name: string; order: number; tasks: number; start_day: number; finish_day: number };
export type DesignPhase = { id: string; name: string; order: number; decides: string; components: string[] };
export type DesignLoop = { source_phase: string; target_phase: string; count: number; kinds: string[]; example: string; meaning: string };
export type BuildSequence = {
  tasks: BuildTask[];
  stages: BuildStage[];
  total_days: number;
  critical_path: string[];
  design_phases: DesignPhase[];
  design_loops: DesignLoop[];
  issues: { code: string; component: string; message: string }[];
  assumptions: string[];
};

export type DesignInfo = {
  title: string;
  request: string;
  reply: string;
  changes: string[];
  assumptions: string[];
  brief_uri: string;
  source?: "chat" | "proposal"; // stage D7: written by the model, or edits the person accepted
  edits?: string[];
  reviewer?: string | null;
  decision?: "approved" | "referred" | "rejected" | null;
  engine_reasons?: string[];
};

export type DesignChatReply = {
  reply: string;
  run_id: string | null;
  changes: string[];
  questions: string[];
  assumptions: string[];
  problems: string[];
  cost_usd: number;
  engine?: Disposition | null; // the engine's disposition of a change (stage D7, OD-90)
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
  category?: string | null;
  why?: string | null;
  clause?: string | null;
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

// Stage D4 (OD-87): design intent, kept as checks and checked again on every change.
export type IntentKind = "requirement" | "rule" | "function" | "structure";
export type IntentStatus = "holds" | "broken" | "unchecked";
export type IntentVerdict = "kept" | "broken" | "changed_by_request" | "dropped_by_request" | "gone" | "new";

export interface Intent {
  id: string;
  kind: IntentKind;
  origin: "brief" | "pack" | "plan";
  statement: string;
  why: string;
  parts: string[];
  check: { type: string; params: Record<string, unknown> };
  status: IntentStatus;
  expected: string;
  measured: string;
  source: Locator | null;
}

export interface IntentChange {
  intent: string;
  statement: string;
  verdict: IntentVerdict;
  before: string;
  after: string;
  note: string;
}

export interface DesignIntent {
  schema_version: string;
  plan_uri: string | null;
  previous_uri: string | null;
  intents: Intent[];
  changes: IntentChange[];
}

// Stage D5 (OD-88): the pack's rule base applied to a plan.
export interface KnowledgeRule {
  id: string;
  family: string;
  title: string;
  category: string;
  applies_to: string;
  room_type: string | null;
  quantity: string;
  unit: string | null;
  comparison: string;
  value: number | null;
  why: string;
  clause: string | null;
  reference: string | null;
  parts: string[];
  source: Locator | null;
}

export interface PackSetting {
  at: string;
  value: unknown;
  unit: string;
  means: string;
  used_by: string[];
  reference: string | null;
}

export interface PackRelation {
  id: string;
  statement: string;
  expression: string;
  holds: boolean | null;
  why: string;
  detail: string;
}

export interface RoomTypeInfo {
  type: string;
  name: string;
  habitable: boolean;
  private: boolean;
  wet: boolean;
  daylight: string;
  rules: string[];
}

export interface DomainKnowledge {
  pack: string;
  illustrative: boolean;
  files: { file: string; sha256: string }[];
  code: { name: string | null; status: string; decision: string | null; note: string };
  room_types: RoomTypeInfo[];
  rules: KnowledgeRule[];
  settings: PackSetting[];
  relations: PackRelation[];
  issues: { code: string; message: string; at: string | null }[];
}

// Verification (floor-plan stage D6, OD-89): the run against the pack's requirements, and its results
// against one another.
export interface VerificationEvidence {
  kind: string;
  ref: string;
  passed: boolean;
  message: string;
}

export interface RequirementResult {
  id: string;
  kind: string;
  level: string;
  statement: string;
  verdict: "met" | "not_met" | "not_evidenced" | "not_applicable";
  evidence: VerificationEvidence[];
  tests: string[];
  validated_by: string | null;
  note: string;
}

export interface CrossCheck {
  id: string;
  statement: string;
  passed: boolean | null;
  detail: string;
  checked: number;
}

export interface Verification {
  schema_version: string;
  plan_uri: string | null;
  requirements: RequirementResult[];
  cross_checks: CrossCheck[];
  summary: Record<string, number>;
}

// AI proposes, the engine disposes (floor-plan stage D7, OD-90): contracts/schemas design_proposals.
export type Tier = "must" | "should" | "cost";
export type ProposalMeasure = { key: string; label: string; unit: string; tier: Tier; better: "lower" | "higher"; value: number | null };
export type ProposalDelta = {
  key: string;
  label: string;
  unit: string;
  tier: Tier;
  before: number | null;
  after: number | null;
  effect: "better" | "worse" | "same";
};
export type ProposalFinding = { code: string; message: string; parts: string[] };
export type Proposal = {
  id: string;
  source: "engine" | "model" | "person";
  title: string;
  why: string;
  edits: string[];
  addresses: string[];
  cites: string[];
};
export type Disposition = {
  proposal: Proposal;
  decision: "approved" | "referred" | "rejected";
  reasons: string[];
  rule: string | null;
  validated: boolean;
  verified: boolean;
  changes: string[];
  deltas: ProposalDelta[];
  gains: string[];
  costs: string[];
  rank: number | null;
  dominated_by: string | null;
  reach: Record<string, number>;
  stated_changed: string[];
};
export type ForesightPath = { edits: string[]; steps: { edit: string; change: string; values: (number | null)[] }[]; disposition: Disposition };
export type DesignProposals = {
  run_id: string;
  locked: string[];
  set_aside: string[];
  chosen: string[];
  measures: ProposalMeasure[];
  findings: ProposalFinding[];
  chosen_disposition: Disposition | null;
  origin: { run_id: string; request: string; intents: number; brief_sha256: string; stated: string[] } | null;
  foresight: { depth: number; beam: number; explored: number; pruned: number; paths: ForesightPath[] } | null;
  dispositions: Disposition[];
  policy: string[];
  digest: string;
};
export type ProposeRequest = { locked: string[]; set_aside: string[]; chosen: string[]; person: string[][]; ask_model: boolean; depth: number };

// Stage D8 (OD-91): the plan in three dimensions, checked by Pascal Editor's code and by ours.
export type SpaceRoom = { room: string; name: string; level: number; floor_mm: number; ceiling_mm: number | null; clear_height_mm: number | null; area_m2: number; volume_m3: number | null };
export type SpaceStack = { upper: string; lower: string; overlap_m2: number; upper_wet: boolean; lower_wet: boolean; lower_habitable: boolean };
export type SpaceStair = {
  room: string;
  level: number;
  to_level: number;
  layout: "straight" | "l" | "u";
  turn: "left" | "right" | null;
  flights: number[];
  riser_mm: number;
  going_mm: number;
  comfort_mm: number;
  headroom_mm: number | null;
  diagnostics: string[];
  opening: [number, number][] | null;
  opening_m2: number;
  opening_outside_room_m2: number;
};
export type SpaceWalk = { room: string; pascal: boolean | null; ours: boolean | null };
export type SpaceFinding = { source: "pascal" | "edp"; code: string; message: string; parts: string[]; severity: "info" | "review" };
export type SpaceAgreement = { id: string; statement: string; agree: boolean | null; detail: string; checked: number };
export type PascalNode = { id: string; type: string; parentId: string | null; [key: string]: unknown };
export type SpatialModel = {
  schema_version: string;
  plan_uri: string | null;
  engine: string | null;
  spaces: SpaceRoom[];
  stacks: SpaceStack[];
  stairs: SpaceStair[];
  walks: SpaceWalk[];
  findings: SpaceFinding[];
  agreements: SpaceAgreement[];
  scene: PascalNode[];
};

// Stage D9 (OD-92): a plan edited in 3D. Pascal Editor's scene graph, and what the engine made of an edit.
export type PascalSceneGraph = {
  nodes: Record<string, { id: string; type: string; parentId: string | null; [k: string]: unknown }>;
  rootNodeIds: string[];
};
export type SceneReply = {
  disposition: Disposition;
  flags: Flag[];
  added: string[];
  removed: string[];
  run_id: string | null;
};
