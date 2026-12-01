import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, watchRun } from "./api";
import { Chat } from "./components/Chat";
import { Inspector, type Selection } from "./components/Inspector";
import { BLOCK_META, Pipeline } from "./components/Pipeline";
import { RunsList } from "./components/RunsList";
import { type Scan, Workspace } from "./components/Workspace";
import { sheetBox } from "./geometry";
import type {
  BlockInfo,
  BlockState,
  ChatStatus,
  DesignGraph,
  Flag,
  Geometry,
  RunEvent,
  RunSummary,
  RunView,
  SimilarParts,
  Spend,
} from "./types";

// three.js is large: load the 3D viewer only when a 3D model is opened.
const Viewer3D = lazy(() => import("./components/Viewer3D").then((m) => ({ default: m.Viewer3D })));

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
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [view, setView] = useState<RunView | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [states, setStates] = useState<Record<string, BlockState>>({});
  const [geometry, setGeometry] = useState<Geometry | null>(null);
  const [graph, setGraph] = useState<DesignGraph | null>(null);
  const [similar, setSimilar] = useState<SimilarParts | null>(null);
  const [scan, setScan] = useState<Scan | null>(null);
  const [selection, setSelection] = useState<Selection>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"read" | "ask">("read");
  const [chatStatus, setChatStatus] = useState<ChatStatus | null>(null);
  const [spend, setSpend] = useState<Spend | null>(null);
  const [runsOpen, setRunsOpen] = useState(true);
  const [dragging, setDragging] = useState(false);
  const loaded = useRef<Set<string>>(new Set());
  const stopWatch = useRef<() => void>(() => undefined);
  const fileInput = useRef<HTMLInputElement>(null);

  const refreshRuns = useCallback(() => {
    api.runs().then(setRuns).catch(() => undefined);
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
      } else if (a.kind === "similar_parts" && a.uri.startsWith("fabric://")) {
        loaded.current.add(a.uri);
        setSimilar(await api.artifact<SimilarParts>(a.uri));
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
    setSimilar(null);
    setScan(null);
    setSelection(null);
    loaded.current = new Set();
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

  const review = async (decision: "approve" | "reject", reviewer: string) => {
    if (!runId) return;
    try {
      await api.review(runId, decision, reviewer);
      follow(runId);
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
      <h2>Read an engineering drawing</h2>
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
              <button key={s} className="quick-item" onClick={() => begin(() => api.runSample(s))}>
                <span className={`kind-badge kind-${s.split(".").pop()?.toLowerCase()}`}>{s.split(".").pop()?.toUpperCase()}</span>
                {s}
              </button>
            ))}
          </div>
        </div>
      )}
      <p className="welcome-note">Use samples or internal drawings. Do not upload client drawings to this proof of concept.</p>
    </div>
  );

  const nonInfoFlags = flags.filter((f) => f.severity !== "info").length;
  const infoFlags = flags.length - nonInfoFlags;
  const stateKey = view ? (view.running ? "running" : view.status.state) : runId ? "unknown" : "";
  const onDrop = (ev: React.DragEvent) => {
    ev.preventDefault();
    setDragging(false);
    const f = ev.dataTransfer.files?.[0];
    if (f) begin(() => api.upload(f));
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
          <span className="tag">POC</span>
        </div>
        <div className="controls">
          {samples.length > 0 && (
            <>
              <label htmlFor="sample">Sample</label>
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
              <button onClick={() => begin(() => api.runSample(sample))} disabled={!sample}>
                Run sample
              </button>
            </>
          )}
          <button className="secondary" onClick={() => fileInput.current?.click()}>
            Upload a file
          </button>
          <input
            ref={fileInput}
            type="file"
            accept=".dxf,.dwg,.pdf,.step,.stp,.stl,.igs,.iges,.png,.jpg,.jpeg,.tif,.tiff"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) begin(() => api.upload(f));
              e.target.value = "";
            }}
          />
          {spend && chatStatus?.available && (
            <span className="spend" title="Model calls logged by the Model Gateway">
              Model spend {money(spend.spent_usd)}
            </span>
          )}
        </div>
      </header>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      <section className="runbar" aria-label="Current run">
        {runId ? (
          <div className="runbar-info">
            <span className="runbar-file">{view?.upload?.filename ?? "Starting…"}</span>
            {view?.upload?.kind && <span className="kind-badge">{view.upload.kind.toUpperCase()}</span>}
            <span className={`status-chip status-${stateKey}`}>{runState}</span>
            {nonInfoFlags > 0 && <span className="chip chip-warn">{nonInfoFlags} to review</span>}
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
        <Pipeline blocks={blocks} states={states} flags={flagCounts} />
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
          <RunsList runs={runs} current={runId} onOpen={open} onCollapse={() => setRunsOpen(false)} />
        ) : (
          <button className="runs-rail" onClick={() => setRunsOpen(true)} aria-label="Show the runs list" title="Show the runs list">
            <span>»</span>
            <span className="runs-rail-text">Runs {runs.length}</span>
          </button>
        )}
        {solids.length > 0 && runId ? (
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
          />
        )}
        <div className="side">
          <div className="tabs" role="tablist" aria-label="Right panel">
            <button role="tab" id="tab-read" aria-selected={tab === "read"} aria-controls="panel-read" onClick={() => setTab("read")}>
              Read from the drawing
            </button>
            <button role="tab" id="tab-ask" aria-selected={tab === "ask"} aria-controls="panel-ask" onClick={() => setTab("ask")}>
              Ask about it
            </button>
          </div>
          <div role="tabpanel" id="panel-read" aria-labelledby="tab-read" hidden={tab !== "read"} className="panel">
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
            />
          </div>
          <div role="tabpanel" id="panel-ask" aria-labelledby="tab-ask" hidden={tab !== "ask"} className="panel">
            <Chat
              runId={runId}
              status={chatStatus}
              spend={spend}
              selectedKey={selection?.key ?? null}
              onCite={cite}
              onAnswered={refreshSpend}
            />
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
