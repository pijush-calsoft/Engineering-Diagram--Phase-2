import type {
  PascalSceneGraph,
  SceneReply,
  BlockInfo,
  ChatStatus,
  CitedAnswer,
  DesignChatReply,
  DesignInfo,
  DesignProposals,
  Disposition,
  FeatureEdit,
  LineageRecord,
  Mesh,
  ProposeRequest,
  QueueItem,
  RunEvent,
  RunSummary,
  RunView,
  SignedRecord,
  SignedVerification,
  Spend,
} from "./types";

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = typeof body.detail === "string" ? body.detail : body.detail?.message;
    throw new Error(detail ?? `Request failed with status ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  blocks: () => fetch("/api/blocks").then((r) => json<BlockInfo[]>(r)),
  samples: () => fetch("/api/samples").then((r) => json<string[]>(r)),
  // reviewReadings: block 2 stops so a person confirms or corrects the readings (deck SD-2).
  runSample: (name: string, reviewReadings = false) =>
    fetch(`/api/runs/sample?name=${encodeURIComponent(name)}${reviewReadings ? "&review_readings=true" : ""}`, {
      method: "POST",
    }).then((r) => json<{ run_id: string }>(r)),
  // pipeline "floor_plan_read" reads a floor-plan DXF into a plan (phase C, OD-82).
  upload: (file: File, pipeline?: string, reviewReadings = false) => {
    const form = new FormData();
    form.append("file", file);
    const params = new URLSearchParams();
    if (pipeline) params.set("pipeline", pipeline);
    if (reviewReadings) params.set("review_readings", "true");
    const query = params.size ? `?${params}` : "";
    return fetch(`/api/runs${query}`, { method: "POST", body: form }).then((r) => json<{ run_id: string }>(r));
  },
  run: (id: string) => fetch(`/api/runs/${id}`).then((r) => json<RunView>(r)),
  artifact: <T>(uri: string) => fetch(`/api/artifact?uri=${encodeURIComponent(uri)}`).then((r) => json<T>(r)),
  // `block` is the review stop the reviewer was shown: the server refuses a decision for a stop the run
  // has already left (a second click or a queued request), so it cannot sign off the next stop.
  // `corrections` (a reading review only): parameter id -> corrected value in the drawing's units.
  review: (
    id: string,
    decision: "approve" | "reject",
    reviewer: string,
    block?: string,
    corrections?: Record<string, number>,
    features?: FeatureEdit[],
  ) =>
    fetch(`/api/runs/${id}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, reviewer, block, corrections: corrections ?? {}, features: features ?? [] }),
    }).then((r) => json<unknown>(r)),
  chatStatus: () => fetch("/api/chat").then((r) => json<ChatStatus>(r)),
  chat: (id: string, question: string, history: { question: string; answer: string }[], signal?: AbortSignal) =>
    fetch(`/api/runs/${id}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, history }),
      signal,
    }).then((r) => json<CitedAnswer>(r)),
  usage: () => fetch("/api/usage").then((r) => json<Spend>(r)),
  runs: () => fetch("/api/runs").then((r) => json<RunSummary[]>(r)),
  mesh: (id: string) => fetch(`/api/runs/${id}/mesh`).then((r) => json<Mesh>(r)),
  model: (id: string) => fetch(`/api/runs/${id}/model`).then((r) => json<Mesh>(r)),
  rerun: (id: string, overrides: Record<string, number>) =>
    fetch(`/api/runs/${id}/rerun`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ overrides }),
    }).then((r) => json<{ run_id: string }>(r)),
  reportUrl: (id: string) => `/api/runs/${id}/report.docx`,
  reportPdfUrl: (id: string) => `/api/runs/${id}/report.pdf`,
  // The locked signed copy, written once when block 8's sign-off is approved (404 before).
  signed: (id: string) => fetch(`/api/runs/${id}/signed`).then((r) => json<SignedRecord>(r)),
  signedVerify: (id: string) => fetch(`/api/runs/${id}/signed/verify`).then((r) => json<SignedVerification>(r)),
  signedDocxUrl: (id: string) => `/api/runs/${id}/signed.docx`,
  signedPdfUrl: (id: string) => `/api/runs/${id}/signed.pdf`,
  lineage: (id: string) => fetch(`/api/runs/${id}/lineage`).then((r) => json<LineageRecord[]>(r)),
  lineageJsonlUrl: (id: string) => `/api/runs/${id}/lineage.jsonl`,
  openLineageUrl: (id: string) => `/api/runs/${id}/openlineage.json`,
  reviewQueue: () => fetch("/api/review-queue").then((r) => json<QueueItem[]>(r)),
  resume: (id: string) => fetch(`/api/runs/${id}/resume`, { method: "POST" }).then((r) => json<unknown>(r)),
  sourceUrl: (id: string) => `/api/runs/${id}/source`,
  // Floor plans (OD-79): a design-chat turn creates a plan, or changes the plan of run_id as a new run.
  designChat: (message: string, runId: string | null, history: { role: "person" | "assistant"; text: string }[]) =>
    fetch("/api/designs/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, run_id: runId, history }),
    }).then((r) => json<DesignChatReply>(r)),
  design: (id: string) => fetch(`/api/runs/${id}/design`).then((r) => json<DesignInfo[]>(r)),
  // Stage D7 (OD-90): the engine's proposals for a designed plan, each disposed of; accepting starts a run.
  proposals: (id: string, body: ProposeRequest) =>
    fetch(`/api/designs/${id}/proposals`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then((r) => json<DesignProposals>(r)),
  acceptProposal: (id: string, edits: string[], locked: string[], reviewer: string) =>
    fetch(`/api/designs/${id}/accept`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ edits, locked, reviewer }),
    }).then((r) => json<{ run_id: string; disposition: Disposition }>(r)),
  planDxfUrl: (id: string) => `/api/runs/${id}/plan.dxf`,
  // Stage D9 (OD-92): the plan edited in 3D in Pascal's editor, judged by the engine, accepted as a change run.
  scene: (id: string) => fetch(`/api/runs/${id}/scene`).then((r) => json<PascalSceneGraph>(r)),
  sceneCheck: (id: string, scene: PascalSceneGraph, locked: string[]) =>
    fetch(`/api/runs/${id}/scene/check`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene, locked }),
    }).then((r) => json<SceneReply>(r)),
  sceneAccept: (id: string, scene: PascalSceneGraph, locked: string[], reviewer: string) =>
    fetch(`/api/runs/${id}/scene/accept`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene, locked, reviewer }),
    }).then((r) => json<SceneReply>(r)),
  planIfcUrl: (id: string) => `/api/runs/${id}/plan.ifc`,
};

const SUBJECTS = ["run.planned", "run.block.started", "run.block.completed", "run.block.failed"];

/** Live run events over SSE (plan §4.3). Calls onEnd when the run stops or pauses. */
export function watchRun(id: string, onEvent: (e: RunEvent) => void, onEnd: () => void): () => void {
  const source = new EventSource(`/api/runs/${id}/events`);
  for (const subject of SUBJECTS) {
    source.addEventListener(subject, (m) => onEvent(JSON.parse((m as MessageEvent).data)));
  }
  source.addEventListener("end", () => {
    source.close();
    onEnd();
  });
  source.onerror = () => {
    source.close();
    onEnd();
  };
  return () => source.close();
}
