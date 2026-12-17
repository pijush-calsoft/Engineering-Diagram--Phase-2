import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, watchRun } from "./api";
import { Audit } from "./components/Audit";
import { Chat } from "./components/Chat";
import { ComponentsPanel } from "./components/ComponentsPanel";
import type { PartsView } from "./components/FlowsViews";
import { DesignChat } from "./components/DesignChat";
import { FloorPlanView } from "./components/FloorPlanView";
import { Inspector, type Selection } from "./components/Inspector";
import { MenuButton } from "./components/MenuButton";
import { BLOCK_META, Pipeline } from "./components/Pipeline";
import { PlanPanel } from "./components/PlanPanel";
import { type DesignResults, Results } from "./components/Results";
import { ReviewQueue } from "./components/ReviewQueue";
import { RunsList } from "./components/RunsList";
import { type Scan, Workspace } from "./components/Workspace";
import { sheetBox } from "./geometry";
import type {
  BuildSequence,
  DesignIntent,
  DomainKnowledge,
  BuildingFlows,
  BuildingGraph,
  BlockInfo,
  BlockState,
  CadScript,
  ChatStatus,
  DesignGraph,
  Envelopes,
  FeatureEdit,
  Flag,
  FloorPlan,
  Geometry,
  Margins,
  QueueItem,
  Report,
  RunEvent,
  RunSummary,
  RunView,
  SimilarParts,
  SolverRuns,
  Spend,
  SpatialModel,
} from "./types";

// Stable empty values: the 3D viewer rebuilds its scene when its props change.
const NO_SOLIDS: never[] = [];
const NOTHING_TRACED = new Set<string>();
const NO_RESULTS: DesignResults = { script: null, margins: null, solverRuns: null, envelope: null, report: null };
const RESULT_KINDS: Record<string, keyof DesignResults> = {
  cad_script: "script",
  margins: "margins",
  solver_runs: "solverRuns",
  envelope: "envelope",
  report: "report",
};

// three.js is large: load the 3D viewer only when a 3D model is opened.
const Viewer3D = lazy(() => import("./components/Viewer3D").then((m) => ({ default: m.Viewer3D })));
const SpaceView = lazy(() => import("./components/SpaceView").then((m) => ({ default: m.SpaceView })));

const RUN_STATE_TEXT: Record<string, string> = {
  completed: "Completed",
  awaiting_review: "Waiting for review",
  stopped: "Stopped on an error",
  rejected: "Rejected",
  unknown: "Starting",
};

function stateFromEvent(e: RunEvent): BlockState | null {
  if (e.subject === "run.block.started") return "running";
  if (e.subject === "run.block.failed") return "failed";
  if (e.subject === "run.block.completed") return e.payload.status === "needs_review" ? "review" : "done";
  return null;
}

// Plain-language event lines for the activity timeline.
const EVENT_TEXT: Record<string, string> = {
  "run.planned": "Run planned",
  "run.block.started": "Started",
  "run.block.completed": "Finished",
  "run.block.failed": "Failed",
  "catalogue.lineage.recorded": "Lineage recorded",
  "review.requested": "Review requested",
  "review.decided": "Review decided",
};
const STATUS_TEXT: Record<string, string> = { ok: "ok", needs_review: "needs review", failed: "failed" };

function eventKind(e: RunEvent): string {
  if (e.subject === "run.block.failed" || e.payload.status === "failed") return "bad";
  if (e.payload.status === "needs_review" || e.subject.startsWith("review")) return "warn";
  if (e.subject === "run.block.completed") return "ok";
  if (e.subject === "run.block.started") return "run";
  return "info";
}

// Group samples by file type for the dropdown.
const SAMPLE_GROUP: Record<string, string> = {
  dxf: "DXF drawings",
  dwg: "DWG drawings",
  pdf: "PDF drawings",
  png: "Scans",
  jpg: "Scans",
  tif: "Scans",
  step: "STEP models",
  stp: "STEP models",
  iges: "IGES models",
  igs: "IGES models",
  stl: "STL meshes",
};

function money(usd: number): string {
  return usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`;
}

export function App() {
  const [blocks, setBlocks] = useState<BlockInfo[]>([]);
  const [samples, setSamples] = useState<string[]>([]);
  const [sample, setSample] = useState("");
  // Deck SD-2: stop after the drawing is read so a person confirms each value. Remembered per browser.
  const [reviewReadings, setReviewReadingsState] = useState<boolean>(() => {
    try {
      return localStorage.getItem("edp.reviewReadings") !== "false";
    } catch {
      return true;
    }
  });
  const setReviewReadings = (on: boolean) => {
    setReviewReadingsState(on);
    try {
      localStorage.setItem("edp.reviewReadings", String(on));
    } catch {
      /* storage blocked: the choice lasts for this page only */
    }
  };
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [view, setView] = useState<RunView | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [states, setStates] = useState<Record<string, BlockState>>({});
  const [geometry, setGeometry] = useState<Geometry | null>(null);
  const [graph, setGraph] = useState<DesignGraph | null>(null);
  // Reading review: the entities picked on the drawing for a missed feature (null when not picking).
  const [pick, setPick] = useState<string[] | null>(null);
  const togglePick = useCallback((h: string) => setPick((p) => (p ? (p.includes(h) ? p.filter((x) => x !== h) : [...p, h]) : p)), []);
  const [similar, setSimilar] = useState<SimilarParts | null>(null);
  const [scan, setScan] = useState<Scan | null>(null);
  const [selection, setSelection] = useState<Selection>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"read" | "check" | "ask" | "audit" | "design" | "plan" | "parts">("read");
  // Floor plans (OD-79): the plan of the run on screen, the room picked on it, and whether a new design is
  // being described (no run yet).
  const [plan, setPlan] = useState<FloorPlan | null>(null);
  const [planRoom, setPlanRoom] = useState<string | null>(null);
  // Stage D1: the plan's building graph (components and links), shown in the Components tab.
  const [building, setBuilding] = useState<BuildingGraph | null>(null);
  // Stage D2: its load path, routes and dependencies, and which of Parts, Loads or Routes the tab and plan show.
  const [flows, setFlows] = useState<BuildingFlows | null>(null);
  const [partsView, setPartsView] = useState<PartsView>("parts");
  // Stage D3: its build order, and the day of the build the plan shows in the Build view.
  const [sequence, setSequence] = useState<BuildSequence | null>(null);
  const [intent, setIntent] = useState<DesignIntent | null>(null);
  const [knowledge, setKnowledge] = useState<DomainKnowledge | null>(null);
  const [buildDay, setBuildDay] = useState(0);
  const [designing, setDesigning] = useState(false);
  const [designKey, setDesignKey] = useState(0);
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [queueOpen, setQueueOpen] = useState(false);
  const [results, setResults] = useState<DesignResults>(NO_RESULTS);
  const [previous, setPrevious] = useState<{ runId: string; margin: number; thickness: number | null } | null>(null);
  const [surface, setSurface] = useState<"drawing" | "model" | "space" | "edit">("drawing");
  const [space, setSpace] = useState<SpatialModel | null>(null);
  const [chatStatus, setChatStatus] = useState<ChatStatus | null>(null);
  const [spend, setSpend] = useState<Spend | null>(null);
  const [runsOpen, setRunsOpen] = useState(true);
  const [dragging, setDragging] = useState(false);
  const loaded = useRef<Set<string>>(new Set());
  const stopWatch = useRef<() => void>(() => undefined);
  const fileInput = useRef<HTMLInputElement>(null);
  const planInput = useRef<HTMLInputElement>(null);

  const refreshRuns = useCallback(() => {
    api.runs().then(setRuns).catch(() => undefined);
    api.reviewQueue().then(setQueue).catch(() => undefined);
  }, []);
  const refreshSpend = useCallback(() => {
    api.usage().then(setSpend).catch(() => undefined);
  }, []);

  useEffect(() => {
    api.blocks().then(setBlocks).catch((e) => setError(`Cannot reach the console API: ${e.message}`));
    api.samples().then((s) => {
      setSamples(s);
      setSample(s[0] ?? "");
    });
    api.chatStatus().then(setChatStatus).catch(() => setChatStatus(null));
    refreshSpend();
    refreshRuns();
  }, [refreshRuns, refreshSpend]);

  const cite = useCallback(
    (key: string, handles: Set<string>) => setSelection((s) => (s?.key === key ? null : { key, handles })),
    [],
  );

  const refresh = useCallback(async (id: string) => {
    const v = await api.run(id);
    setView(v);
    // The strip follows the run's stored results, so a run opened later (or after a server
    // restart, when no events are replayed) shows where it got to. Only the last result can
    // still be waiting: approving a review emits no block event.
    const results = v.status.results;
    const stored = Object.fromEntries(
      results.map((r, i): [string, BlockState] => {
        if (r.status === "failed") return [r.block, "failed"];
        const waiting = r.status === "needs_review" && i === results.length - 1 && v.status.state === "awaiting_review";
        return [r.block, waiting ? "review" : "done"];
      }),
    );
    setStates((prev) => ({ ...prev, ...stored }));
    const last = v.status.results.at(-1);
    // At a review stop, show the tab that holds the decision, once per stop.
    if (v.status.state === "awaiting_review" && last && !loaded.current.has(`stop:${last.block}`)) {
      if (v.pipeline?.startsWith("floor_plan")) {
        loaded.current.add(`stop:${last.block}`);
        setTab("plan"); // floor-plan stops are decided in the Plan panel
      } else if (last.block === "b2_interpretation" && last.flags.some((f) => f.code === "READING_REVIEW")) {
        loaded.current.add(`stop:${last.block}`);
        setTab("read"); // the reading review is in Read from the drawing
      }
    }
    if (v.upload?.kind === "image" && !loaded.current.has("scan")) {
      loaded.current.add("scan");
      const url = api.sourceUrl(id);
      const img = new Image();
      img.onload = () => setScan({ url, w: img.naturalWidth, h: img.naturalHeight });
      img.src = url;
    }
    for (const a of v.artifacts) {
      if (loaded.current.has(a.uri)) continue;
      if (a.kind === "geometry") {
        loaded.current.add(a.uri);
        setGeometry(await api.artifact<Geometry>(a.uri));
      } else if (a.kind === "design_graph") {
        loaded.current.add(a.uri);
        setGraph(await api.artifact<DesignGraph>(a.uri));
      } else if (a.kind === "floor_plan" && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        setPlan(await api.artifact<FloorPlan>(a.uri));
      } else if (a.kind === "building_graph" && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        setBuilding(await api.artifact<BuildingGraph>(a.uri));
      } else if (a.kind === "building_flows" && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        setFlows(await api.artifact<BuildingFlows>(a.uri));
      } else if (a.kind === "spatial_model" && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        setSpace(await api.artifact<SpatialModel>(a.uri));
      } else if (a.kind === "build_sequence" && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        const seq = await api.artifact<BuildSequence>(a.uri);
        setSequence(seq);
        setBuildDay(Math.ceil(seq.total_days));
      } else if (a.kind === "design_intent" && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        setIntent(await api.artifact<DesignIntent>(a.uri));
      } else if (a.kind === "domain_knowledge" && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        setKnowledge(await api.artifact<DomainKnowledge>(a.uri));
      } else if (a.kind === "similar_parts" && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        setSimilar(await api.artifact<SimilarParts>(a.uri));
      } else if (a.kind in RESULT_KINDS && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        const doc = await api.artifact<CadScript | Margins | SolverRuns | Envelopes | Report>(a.uri);
        setResults((r) => ({ ...r, [RESULT_KINDS[a.kind]]: doc }) as DesignResults);
        if (a.kind === "cad_script") setTab("check"); // a model is on its way: show the design check
      }
    }
    // The run this one changed: its margin, to compare against.
    if (v.parent && !loaded.current.has("parent")) {
      loaded.current.add("parent");
      const pv = await api.run(v.parent);
      const uri = (kind: string) => pv.artifacts.find((a) => a.kind === kind && a.uri.startsWith("fabric://"))?.uri;
      const [m, s] = [uri("margins"), uri("cad_script")];
      if (m) {
        const margin = (await api.artifact<Margins>(m)).margins[0]?.margin;
        const t = s ? (await api.artifact<CadScript>(s)).parameters.find((p) => p.name === "thickness") : undefined;
        if (margin !== undefined) setPrevious({ runId: v.parent, margin, thickness: t ? Number(t.value) : null });
      }
    }
  }, []);

  const follow = useCallback(
    (id: string) => {
      stopWatch.current();
      stopWatch.current = watchRun(
        id,
        (e) => {
          setEvents((prev) => (prev.some((p) => p.seq === e.seq) ? prev : [...prev, e]));
          const s = stateFromEvent(e);
          if (s) setStates((prev) => ({ ...prev, [e.payload.block]: s }));
          if (e.subject === "run.block.completed") refresh(id);
        },
        () => {
          refresh(id);
          refreshRuns();
          refreshSpend();
        },
      );
    },
    [refresh, refreshRuns, refreshSpend],
  );

  const reset = () => {
    setError(null);
    setView(null);
    setEvents([]);
    setStates({});
    setGeometry(null);
    setGraph(null);
    setPick(null);
    setSimilar(null);
    setScan(null);
    setSelection(null);
    setResults(NO_RESULTS);
    setPrevious(null);
    setSurface("drawing");
    setPlan(null);
    setPlanRoom(null);
    setBuilding(null);
    setFlows(null);
    setSpace(null);
    setSequence(null);
    setIntent(null);
    setKnowledge(null);
    loaded.current = new Set();
  };

  // Start describing a new floor plan in the design chat (no run until the chat produces a brief).
  const startDesign = () => {
    stopWatch.current();
    reset();
    setRunId(null);
    history.replaceState(null, "", location.pathname);
    setDesigning(true);
    setDesignKey((k) => k + 1);
    setTab("design");
  };

  const open = useCallback(
    (id: string) => {
      reset();
      setRunId(id);
      history.replaceState(null, "", `?run=${id}`);
      refresh(id)
        .then(() => follow(id))
        .catch((e) => setError(`Cannot open run ${id}: ${e.message}`));
    },
    [refresh, follow],
  );

  // Stage D9: the 3D editor's page (in a frame) says when the person accepted an edit and a change run started.
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (e.origin !== location.origin || e.data?.type !== "edp-edit3d-accepted" || typeof e.data.runId !== "string") return;
      setSurface("drawing");
      refreshRuns();
      open(e.data.runId);
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [open, refreshRuns]);

  // A run can be opened by link: ?run=<id>
  useEffect(() => {
    const id = new URLSearchParams(location.search).get("run");
    if (id) open(id);
  }, [open]);

  const begin = async (start: () => Promise<{ run_id: string }>) => {
    reset();
    try {
      const { run_id } = await start();
      setRunId(run_id);
      history.replaceState(null, "", `?run=${run_id}`);
      refreshRuns();
      follow(run_id);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const rerun = (overrides: Record<string, number>) => {
    if (runId) begin(() => api.rerun(runId, overrides));
  };

  const review = async (
    decision: "approve" | "reject",
    reviewer: string,
    corrections?: Record<string, number>,
    features?: FeatureEdit[],
  ) => {
    if (!runId) return;
    try {
      await api.review(runId, decision, reviewer, view?.status.results.at(-1)?.block, corrections, features);
      follow(runId);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  // Selecting an item in the design check or the audit trail highlights its source on the drawing
  // (AC-P6-06), so the drawing comes back if the generated model was showing.
  const trace = useCallback(
    (key: string, handles: Set<string>) => {
      setSurface("drawing");
      cite(key, handles);
      // A floor plan is drawn from what was read, not from the DXF: select the room the record came from.
      if (plan) {
        const room = plan.rooms.find((r) => r.sources.some((s) => s.handle && handles.has(s.handle)));
        setPlanRoom(room?.id ?? null);
      }
    },
    [cite, plan],
  );

  // Continue a run that stopped mid-block from its last checkpoint (POST /api/runs/{id}/resume).
  const resume = async (id: string) => {
    try {
      await api.resume(id);
      setQueueOpen(false);
      open(id);
      refreshRuns();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  // A traced value can be linked: ?run=<id>&select=<feature or parameter id>, e.g. hole1.diameter
  useEffect(() => {
    const id = new URLSearchParams(location.search).get("select");
    const node = id ? graph?.nodes.find((n) => n.id === id) : undefined;
    if (node) {
      setSelection({ key: node.id, handles: new Set(node.sources.map((s) => s.handle).filter((h): h is string => !!h)) });
    }
  }, [graph]);

  const flags: Flag[] = useMemo(() => view?.status.results.flatMap((r) => r.flags) ?? [], [view]);
  const flagCounts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const r of view?.status.results ?? []) c[r.block] = r.flags.filter((f) => f.severity !== "info").length;
    return c;
  }, [view]);
  // Values the knowledge graph confirmed are no longer open: drop them from the red marks.
  const settled = useMemo(() => {
    const ids = new Set(similar?.corroborations.filter((c) => c.status === "resolved").map((c) => c.parameter));
    const handles = new Set<string>();
    for (const n of graph?.nodes ?? []) {
      if (ids.has(n.id)) n.sources.forEach((s) => s.handle && handles.add(s.handle));
    }
    return { ids, handles };
  }, [similar, graph]);
  const flagged = useMemo(
    () =>
      new Set(
        flags
          .filter((f) => f.severity !== "info")
          .map((f) => f.target?.handle)
          .filter((h): h is string => !!h && !settled.handles.has(h)),
      ),
    [flags, settled],
  );
  const box = useMemo(() => {
    if (scan) return { x0: 0, y0: 0, x1: scan.w, y1: scan.h };
    return geometry ? sheetBox(geometry.entities) : null;
  }, [geometry, scan]);
  const tb = geometry?.title_block ?? {};
  const runState = view ? (view.running ? "Running" : RUN_STATE_TEXT[view.status.state]) : runId ? "Starting" : "";
  const solids = geometry?.solids ?? [];
  const hasModel = !!view?.artifacts.some((a) => a.block === "b5_opencad" && a.kind === "step" && a.uri.startsWith("fabric://"));
  const peak = useMemo(() => results.solverRuns?.runs[0]?.max_point_mm ?? null, [results.solverRuns]);
  const stoppedRuns = useMemo(() => runs.filter((r) => r.state === "stopped" && !r.running), [runs]);
  const waiting = queue.length + stoppedRuns.length;
  const pipeline = view?.pipeline ?? (!runId && designing ? "floor_plan" : "drawing");
  const isPlan = pipeline.startsWith("floor_plan");
  const shownBlocks = useMemo(
    () => blocks.filter((b) => (b.pipeline ?? "drawing") === pipeline),
    [blocks, pipeline],
  );
  const planTabs = ["design", "plan", "parts", "audit"] as const;
  const drawingTabs = ["read", "check", "ask", "audit"] as const;
  const shownTab = isPlan
    ? (planTabs as readonly string[]).includes(tab)
      ? tab
      : pipeline === "floor_plan_read"
        ? "plan" // a plan read from a drawing is changed by changing the drawing, not by chat
        : "design"
    : (drawingTabs as readonly string[]).includes(tab)
      ? tab
      : "read";

  const titleBlock = (
    <table className="title-block" aria-label="Title block">
      <tbody>
        <tr>
          <td colSpan={2}>
            <span>Part number</span>
            {tb.part_number?.value ?? "not read"}
          </td>
          <td>
            <span>Revision</span>
            {tb.revision?.value ?? "not read"}
          </td>
        </tr>
        <tr>
          <td>
            <span>Material</span>
            {tb.material?.value ?? "not read"}
          </td>
          <td>
            <span>Scale</span>
            {tb.scale?.value ?? "not read"}
          </td>
          <td>
            <span>Units</span>
            {geometry?.units ?? "not stated"}
          </td>
        </tr>
        <tr>
          <td colSpan={3}>
            <span>Tolerances</span>
            {tb.tolerances?.value ?? "not read"}
          </td>
        </tr>
        <tr>
          <td>
            <span>Run</span>
            {runId}
          </td>
          <td>
            <span>File version</span>
            {view?.upload?.commit.slice(0, 10) ?? ""}
          </td>
          <td className={`run-state state-${view?.status.state ?? "unknown"}`}>
            <span>Status</span>
            {runState}
          </td>
        </tr>
      </tbody>
    </table>
  );

  // One quick-start sample per file type, so the start screen shows what the platform reads.
  const quickSamples = useMemo(() => {
    const seen = new Set<string>();
    return samples.filter((s) => {
      const ext = s.split(".").pop()?.toLowerCase() ?? "";
      if (seen.has(ext)) return false;
      seen.add(ext);
      return true;
    }).slice(0, 4);
  }, [samples]);

  const empty = runId ? (
    <div className="loading">
      <span className="spinner" aria-hidden="true" />
      <p>Reading {view?.upload?.filename ?? "the file"}…</p>
    </div>
  ) : (
    <div className="welcome">
      <h2>Read a drawing, or design a floor plan</h2>
      <p>
        The platform reads the file, recognises its features and traces every value back to where it came from on the drawing.
      </p>
      <button className="dropzone" onClick={() => fileInput.current?.click()}>
        <span className="dropzone-icon" aria-hidden="true">
          ⇪
        </span>
        <span className="dropzone-title">Drop a file here, or click to browse</span>
        <span className="dropzone-formats">DXF · DWG · PDF · Scan · STEP · IGES · STL</span>
      </button>
      {quickSamples.length > 0 && (
        <div className="quick">
          <span className="quick-label">Or try a sample</span>
          <div className="quick-list">
            {quickSamples.map((s) => (
              <button key={s} className="quick-item" onClick={() => begin(() => api.runSample(s, reviewReadings))}>
                <span className={`kind-badge kind-${s.split(".").pop()?.toLowerCase()}`}>{s.split(".").pop()?.toUpperCase()}</span>
                {s}
              </button>
            ))}
          </div>
        </div>
      )}
      <div className="quick">
        <span className="quick-label">Or design a floor plan</span>
        <div className="quick-list">
          <button className="quick-item" onClick={startDesign}>
            <span className="kind-badge kind-plan">PLAN</span>
            Describe the rooms you need; change the plan by asking
          </button>
        </div>
      </div>
      <p className="welcome-note">Use samples or internal drawings. Do not upload client drawings to this proof of concept.</p>
    </div>
  );

  const nonInfoFlags = flags.filter((f) => f.severity !== "info").length;
  const infoFlags = flags.length - nonInfoFlags;
  // Flags of a block a person has already decided are no longer "to review".
  const decided = new Set((view?.status.reviews ?? []).map((r) => r.block));
  const openFlags = (view?.status.results ?? [])
    .filter((r) => !decided.has(r.block))
    .reduce((n, r) => n + r.flags.filter((f) => f.severity !== "info").length, 0);
  const stateKey = view ? (view.running ? "running" : view.status.state) : runId ? "unknown" : "";
  const onDrop = (ev: React.DragEvent) => {
    ev.preventDefault();
    setDragging(false);
    const f = ev.dataTransfer.files?.[0];
    if (f) begin(() => api.upload(f, undefined, reviewReadings));
  };

  return (
    <div className="app">
      <header className="masthead">
        <div className="brand">
          <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
            <rect x="2" y="2" width="28" height="28" rx="7" />
            <path d="M9 10h14M9 16h14M9 22h8M21 20l2 2 4-5" />
          </svg>
          <h1>Engineering Diagram Platform</h1>
        </div>
        <div className="controls">
          {samples.length > 0 && (
            <div className="sample-group">
              <label htmlFor="sample" className="visually-hidden">
                Sample
              </label>
              <div className="select-wrap">
                <select id="sample" value={sample} onChange={(e) => setSample(e.target.value)}>
                  {Object.entries(
                    samples.reduce<Record<string, string[]>>((acc, s) => {
                      const g = SAMPLE_GROUP[s.split(".").pop()?.toLowerCase() ?? ""] ?? "Other files";
                      (acc[g] ??= []).push(s);
                      return acc;
                    }, {}),
                  ).map(([group, items]) => (
                    <optgroup key={group} label={group}>
                      {items.map((s) => (
                        <option key={s} value={s}>
                          {s}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </div>
              <button onClick={() => begin(() => api.runSample(sample, reviewReadings))} disabled={!sample}>
                Run sample
              </button>
            </div>
          )}
          <label className="check-toggle" title="Stop after the drawing is read, so you confirm or correct each value first">
            <input type="checkbox" checked={reviewReadings} onChange={(e) => setReviewReadings(e.target.checked)} />
            Confirm readings first
          </label>
          <span className="controls-divider" aria-hidden="true" />
          <button className="secondary" onClick={() => fileInput.current?.click()}>
            Upload a file
          </button>
          <MenuButton
            label="Floor plan"
            items={[
              { label: "Design a floor plan", hint: "Describe the rooms in a chat", onSelect: startDesign },
              { label: "Upload a floor plan", hint: "Read a DXF drawing", onSelect: () => planInput.current?.click() },
            ]}
          />
          <input
            ref={planInput}
            type="file"
            accept=".dxf"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) {
                setDesigning(false);
                setTab("plan");
                begin(() => api.upload(f, "floor_plan_read"));
              }
              e.target.value = "";
            }}
          />
          <input
            ref={fileInput}
            type="file"
            accept=".dxf,.dwg,.pdf,.step,.stp,.stl,.igs,.iges,.png,.jpg,.jpeg,.tif,.tiff"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) begin(() => api.upload(f, undefined, reviewReadings));
              e.target.value = "";
            }}
          />
          <button
            className="secondary queue-toggle"
            aria-expanded={queueOpen}
            aria-controls="review-queue"
            onClick={() => {
              if (!queueOpen) refreshRuns();
              setQueueOpen((o) => !o);
            }}
          >
            Review queue <span className={waiting ? "queue-count is-waiting" : "queue-count"}>{waiting}</span>
          </button>
          {spend && chatStatus?.available && (
            <span className="spend" title="Model calls logged by the Model Gateway">
              <span className="spend-label">Model spend </span>
              {money(spend.spent_usd)}
            </span>
          )}
        </div>
      </header>

      {queueOpen && (
        <ReviewQueue
          items={queue}
          stopped={stoppedRuns}
          current={runId}
          onOpen={(id) => {
            setQueueOpen(false);
            open(id);
          }}
          onResume={resume}
        />
      )}

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      {runId && view?.status.state === "stopped" && !view.running && (
        <div className="stopped-note" role="status">
          <p title={view.status.error ?? undefined}>
            This run stopped before it finished{view.status.error ? `: ${view.status.error}` : ""}. Its completed blocks are
            kept.
          </p>
          <button onClick={() => resume(runId)}>Resume</button>
        </div>
      )}

      <section className="runbar" aria-label="Current run">
        {runId ? (
          <div className="runbar-info">
            <span className="runbar-file" title={view?.upload?.filename ?? view?.design?.title ?? undefined}>
              {view?.upload?.filename ?? view?.design?.title ?? "Starting…"}
            </span>
            {isPlan ? (
              <span className="kind-badge kind-plan">FLOOR PLAN</span>
            ) : (
              view?.upload?.kind && <span className="kind-badge">{view.upload.kind.toUpperCase()}</span>
            )}
            <span className={`status-chip status-${stateKey}`}>{runState}</span>
            {openFlags > 0 ? (
              <span className="chip chip-warn">{openFlags} to review</span>
            ) : (
              nonInfoFlags > 0 && <span className="chip">{nonInfoFlags} reviewed</span>
            )}
            {infoFlags > 0 && <span className="chip">{infoFlags} notes</span>}
            {runs.find((r) => r.run_id === runId)?.data_class === "client" && (
              <span className="chip chip-danger">Client data</span>
            )}
          </div>
        ) : (
          <div className="runbar-info">
            <span className="runbar-file quiet">No run open</span>
          </div>
        )}
        <Pipeline blocks={shownBlocks} states={states} flags={flagCounts} />
      </section>

      <main
        className={`workspace ${runsOpen ? "" : "runs-collapsed"} ${dragging ? "is-dragging" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          if (!dragging) setDragging(true);
        }}
        onDragLeave={(e) => {
          if (e.currentTarget === e.target) setDragging(false);
        }}
        onDrop={onDrop}
      >
        {runsOpen ? (
          <RunsList
            runs={runs}
            current={runId}
            onOpen={(id) => {
              setDesigning(false);
              open(id);
            }}
            onCollapse={() => setRunsOpen(false)}
          />
        ) : (
          <button className="runs-rail" onClick={() => setRunsOpen(true)} aria-label="Show the runs list" title="Show the runs list">
            <span>»</span>
            <span className="runs-rail-text">Runs {runs.length}</span>
          </button>
        )}
        <div className="middle">
          {isPlan ? (
            <>
              {plan && runId && (
                <div className="surface-switch" role="toolbar" aria-label="Show">
                  <button className="layer" aria-pressed={surface === "drawing"} onClick={() => setSurface("drawing")}>
                    Plan
                  </button>
                  <button className="layer" aria-pressed={surface === "model"} onClick={() => setSurface("model")}>
                    3D model
                  </button>
                  {space && (
                    <button className="layer" aria-pressed={surface === "space"} onClick={() => setSurface("space")}>
                      3D space (Pascal)
                    </button>
                  )}
                  {space && space.scene.length > 0 && (
                    <button className="layer" aria-pressed={surface === "edit"} onClick={() => setSurface("edit")}>
                      Edit in 3D
                    </button>
                  )}
                </div>
              )}
              {plan && runId && surface === "edit" && space ? (
                <iframe
                  key={runId}
                  className="edit-3d-frame"
                  title="Edit in 3D (Pascal)"
                  src={`/edit3d.html?run=${encodeURIComponent(runId)}`}
                />
              ) : plan && runId && surface === "space" && space ? (
                <Suspense fallback={<div className="workspace-empty">Loading Pascal's viewer…</div>}>
                  <SpaceView model={space} />
                </Suspense>
              ) : plan && runId && surface === "model" ? (
                <Suspense fallback={<div className="workspace-empty">Loading the 3D viewer…</div>}>
                  <Viewer3D runId={runId} solids={NO_SOLIDS} traced={NOTHING_TRACED} units="mm" source="model" />
                </Suspense>
              ) : plan ? (
                <FloorPlanView
                  plan={plan}
                  graph={building}
                  flows={flows}
                  sequence={sequence}
                  buildDay={buildDay}
                  view={shownTab === "parts" ? partsView : "parts"}
                  selected={planRoom}
                  onSelect={setPlanRoom}
                />
              ) : (
                <div className="workspace-empty">
                  {runId ? (
                    <p>Laying out the plan…</p>
                  ) : (
                    <div className="welcome">
                      <h2>Design a floor plan</h2>
                      <p>
                        Describe it in the design chat on the right. The plan, its drawing and a 3D model appear here; every
                        change you ask for is laid out again as a new run.
                      </p>
                    </div>
                  )}
                </div>
              )}
            </>
          ) : hasModel && runId && (
            <div className="surface-switch" role="toolbar" aria-label="Show">
              <button className="layer" aria-pressed={surface === "drawing"} onClick={() => setSurface("drawing")}>
                Drawing
              </button>
              <button className="layer" aria-pressed={surface === "model"} onClick={() => setSurface("model")}>
                Generated model
              </button>
            </div>
          )}
          {isPlan ? null : hasModel && runId && surface === "model" ? (
            <Suspense fallback={<div className="workspace-empty">Loading the 3D viewer…</div>}>
              <Viewer3D runId={runId} solids={NO_SOLIDS} traced={NOTHING_TRACED} units="mm" source="model" peak={peak} />
            </Suspense>
          ) : solids.length > 0 && runId ? (
            <Suspense fallback={<div className="workspace-empty">Loading the 3D viewer…</div>}>
              <Viewer3D runId={runId} solids={solids} traced={selection?.handles ?? new Set()} units={geometry?.units ?? null} />
            </Suspense>
          ) : (
            <Workspace
              geometry={geometry}
              graph={graph}
              box={box}
              scan={scan}
              traced={selection?.handles ?? new Set()}
              flagged={flagged}
              selectedKey={selection?.key ?? null}
              onSelect={cite}
              titleBlock={titleBlock}
              empty={empty}
              picking={pick ? { picked: new Set(pick), onPick: togglePick } : null}
            />
          )}
        </div>
        <div className="side">
          {isPlan ? (
            <div className="tabs plan-tabs" role="tablist" aria-label="Right panel">
              <button role="tab" id="tab-design" aria-selected={shownTab === "design"} aria-controls="panel-design" onClick={() => setTab("design")}>
                Design chat
              </button>
              <button role="tab" id="tab-plan" aria-selected={shownTab === "plan"} aria-controls="panel-plan" onClick={() => setTab("plan")}>
                Plan
              </button>
              <button role="tab" id="tab-parts" aria-selected={shownTab === "parts"} aria-controls="panel-parts" onClick={() => setTab("parts")}>
                Components
              </button>
              <button role="tab" id="tab-audit" aria-selected={shownTab === "audit"} aria-controls="panel-audit" onClick={() => setTab("audit")}>
                Audit trail
              </button>
            </div>
          ) : (
            <div className="tabs" role="tablist" aria-label="Right panel">
              <button role="tab" id="tab-read" aria-selected={shownTab === "read"} aria-controls="panel-read" onClick={() => setTab("read")}>
                Read from the drawing
              </button>
              <button role="tab" id="tab-check" aria-selected={shownTab === "check"} aria-controls="panel-check" onClick={() => setTab("check")}>
                Design check
              </button>
              <button role="tab" id="tab-ask" aria-selected={shownTab === "ask"} aria-controls="panel-ask" onClick={() => setTab("ask")}>
                Ask about it
              </button>
              <button role="tab" id="tab-audit" aria-selected={shownTab === "audit"} aria-controls="panel-audit" onClick={() => setTab("audit")}>
                Audit trail
              </button>
            </div>
          )}
          <div role="tabpanel" id="panel-design" aria-labelledby="tab-design" hidden={shownTab !== "design"} className="panel">
            <DesignChat
              key={designKey}
              status={chatStatus}
              runId={runId}
              view={view}
              onStarted={(id) => {
                setDesigning(false);
                open(id);
                refreshRuns();
              }}
              onNew={startDesign}
              onAnswered={refreshSpend}
            />
          </div>
          <div role="tabpanel" id="panel-plan" aria-labelledby="tab-plan" hidden={shownTab !== "plan"} className="panel">
            {runId && isPlan ? (
              <PlanPanel runId={runId} view={view} plan={plan} selected={planRoom} onSelect={setPlanRoom} onReview={review} />
            ) : (
              <p className="quiet">The plan appears here once the design chat has laid one out.</p>
            )}
          </div>
          <div role="tabpanel" id="panel-parts" aria-labelledby="tab-parts" hidden={shownTab !== "parts"} className="panel">
            {isPlan && (
              <ComponentsPanel
                graph={building}
                flows={flows}
                sequence={sequence}
                intent={intent}
                knowledge={knowledge}
                buildDay={buildDay}
                onBuildDay={setBuildDay}
                view={partsView}
                onView={setPartsView}
                selected={planRoom}
                onSelect={setPlanRoom}
              />
            )}
          </div>
          <div role="tabpanel" id="panel-read" aria-labelledby="tab-read" hidden={shownTab !== "read"} className="panel">
            {!runId && (
              <div className="panel-empty">
                <p className="panel-empty-title">Nothing read yet</p>
                <p className="quiet">
                  Run a sample or drop a file. Values, features, similar parts and flags appear here, each linked to its place on the
                  drawing.
                </p>
              </div>
            )}
            <Inspector
              geometry={geometry}
              graph={graph}
              similar={similar}
              settled={settled}
              flags={flags}
              box={box}
              view={view}
              selection={selection}
              onSelect={setSelection}
              onReview={review}
              pick={pick}
              onPickChange={setPick}
            />
          </div>
          <div role="tabpanel" id="panel-check" aria-labelledby="tab-check" hidden={shownTab !== "check"} className="panel">
            <Results
              runId={runId}
              view={view}
              results={results}
              previous={previous}
              onRerun={rerun}
              onReview={review}
              selectedKey={selection?.key ?? null}
              onTrace={trace}
            />
          </div>
          <div role="tabpanel" id="panel-ask" aria-labelledby="tab-ask" hidden={shownTab !== "ask"} className="panel">
            <Chat
              runId={runId}
              status={chatStatus}
              spend={spend}
              selectedKey={selection?.key ?? null}
              onCite={cite}
              onAnswered={refreshSpend}
            />
          </div>
          <div role="tabpanel" id="panel-audit" aria-labelledby="tab-audit" hidden={shownTab !== "audit"} className="panel">
            <Audit runId={runId} view={view} active={shownTab === "audit"} selectedKey={selection?.key ?? null} onTrace={trace} />
          </div>
        </div>
        {dragging && (
          <div className="drop-overlay" aria-hidden="true">
            <span>Drop the file to read it</span>
          </div>
        )}
      </main>

      <details className="log">
        <summary>
          <span className="log-chevron" aria-hidden="true" />
          <span className="log-title">Run activity</span>
          <span className="log-count">{events.length}</span>
          {events.length > 0 && (
            <span className="log-last">
              Latest: {EVENT_TEXT[events[events.length - 1].subject] ?? events[events.length - 1].subject}
              {events[events.length - 1].payload.block &&
                ` · ${BLOCK_META[events[events.length - 1].payload.block]?.title ?? events[events.length - 1].payload.block}`}
            </span>
          )}
        </summary>
        {events.length === 0 ? (
          <p className="log-empty">Each block's start and finish appears here while a run is in progress.</p>
        ) : (
          <ol className="timeline">
            {events.map((e) => (
              <li key={e.seq} className={`tl tl-${eventKind(e)}`}>
                <span className="tl-dot" aria-hidden="true" />
                <span className="tl-seq">{e.seq}</span>
                <span className="tl-text">{EVENT_TEXT[e.subject] ?? e.subject}</span>
                {e.payload.block && <span className="tl-block">{BLOCK_META[e.payload.block]?.title ?? e.payload.block}</span>}
                {e.payload.status && <span className={`tl-status st-${e.payload.status}`}>{STATUS_TEXT[e.payload.status] ?? e.payload.status}</span>}
              </li>
            ))}
          </ol>
        )}
      </details>
    </div>
  );
}
