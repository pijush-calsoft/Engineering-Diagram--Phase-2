import { useEffect, useMemo, useState } from "react";
import { OrbitControls } from "@react-three/drei";
import { useThree } from "@react-three/fiber";
import { loadPlugin, useScene } from "@pascal-app/core";
import { configureViewer, useViewer, Viewer } from "@pascal-app/viewer";
import { renderDefinitions } from "@pascal-app/nodes/builtin-definitions";
import { builtinPluginMetadata } from "@pascal-app/nodes/builtin-plugin-metadata";
import type { SpatialModel } from "../types";

// Stage D8 (OD-91): the plan in three dimensions in Pascal Editor's own viewer (vendored in ../pascal/vendor,
// MIT), with what Pascal's checks and ours found beside it. Pascal's elements are drawn by its render
// definitions only; its editor panels are not loaded. Assets resolve on the console's own origin, never on
// Pascal's hosted services (VENDOR.md).
let ready: Promise<void> | null = null;
function pascalReady(): Promise<void> {
  if (!ready) {
    configureViewer({ assetsBaseUrl: "/pascal-assets" });
    ready = loadPlugin({ ...builtinPluginMetadata, nodes: renderDefinitions });
  }
  return ready;
}

type LevelMode = "stacked" | "exploded" | "solo";
type WallMode = "up" | "cutaway";
type Box = { cx: number; cz: number; size: number; height: number };

/** The building's extent from its slabs and levels (metres, Pascal's axes). */
function bounds(model: SpatialModel): Box {
  const pts = model.scene.filter((n) => n.type === "slab").flatMap((n) => (n.polygon as [number, number][]) ?? []);
  const xs = pts.map((p) => p[0]);
  const zs = pts.map((p) => p[1]);
  const height = model.scene.filter((n) => n.type === "level").reduce((h, n) => h + Number(n.height ?? 0), 0);
  if (!xs.length) return { cx: 0, cz: 0, size: 10, height: 3 };
  const [x0, x1, z0, z1] = [Math.min(...xs), Math.max(...xs), Math.min(...zs), Math.max(...zs)];
  return { cx: (x0 + x1) / 2, cz: (z0 + z1) / 2, size: Math.max(x1 - x0, z1 - z0, 1), height };
}

/** Pascal's viewer leaves camera controls to its editor, which is not loaded here: orbit about the building. */
function Frame({ box }: { box: Box }) {
  const camera = useThree((s) => s.camera);
  useEffect(() => {
    const d = box.size * 2.2;
    camera.position.set(box.cx + d * 0.8, box.height + d * 0.7, box.cz + d);
    camera.lookAt(box.cx, box.height / 2, box.cz);
  }, [camera, box]);
  return <OrbitControls makeDefault target={[box.cx, box.height / 2, box.cz]} />;
}

const yesNo = (v: boolean | null) => (v === null ? "not run" : v ? "agree" : "disagree");

export function SpaceView({ model }: { model: SpatialModel }) {
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    pascalReady()
      .then(() => {
        if (!live) return;
        const nodes = Object.fromEntries(model.scene.map((n) => [n.id, n]));
        const roots = model.scene.filter((n) => n.parentId === null).map((n) => n.id);
        const scene = useScene.getState();
        scene.setReadOnly?.(true);
        scene.setScene(nodes, roots);
        setLoaded(true);
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
      useScene.getState().clearScene();
    };
  }, [model]);

  const box = useMemo(() => bounds(model), [model]);
  const [levels, setLevels] = useState<LevelMode>("stacked");
  const [walls, setWalls] = useState<WallMode>("up");
  useEffect(() => useViewer.getState().setLevelMode(levels), [levels]);
  useEffect(() => useViewer.getState().setWallMode(walls), [walls]);
  const review = model.findings.filter((f) => f.severity === "review");
  return (
    <div className="space-view">
      <div className="space-canvas" aria-label="3D model in Pascal Editor's viewer">
        <div className="space-modes" role="toolbar" aria-label="Pascal's view modes">
          {(["stacked", "exploded", "solo"] as const).map((m) => (
            <button key={m} className="layer" aria-pressed={levels === m} onClick={() => setLevels(m)}>
              {m === "stacked" ? "Stacked" : m === "exploded" ? "Exploded" : "One level"}
            </button>
          ))}
          {(["up", "cutaway"] as const).map((m) => (
            <button key={m} className="layer" aria-pressed={walls === m} onClick={() => setWalls(m)}>
              {m === "up" ? "Walls up" : "Cut away"}
            </button>
          ))}
        </div>
        {error ? (
          <div className="workspace-empty">Pascal's viewer could not start: {error}</div>
        ) : loaded ? (
          <Viewer perf={false} defaultRender={{ textures: false }}>
            <Frame box={box} />
          </Viewer>
        ) : (
          <div className="workspace-empty">Loading Pascal's viewer…</div>
        )}
      </div>
      <aside className="space-side">
        <p className="space-engine">
          {model.engine ? `Checked by ${model.engine} and by the platform` : "Pascal's checks did not run: the platform's alone"}
        </p>
        <h3>Pascal and the platform</h3>
        <ul className="space-agree">
          {model.agreements.map((g) => (
            <li key={g.id} className={g.agree === false ? "bad" : g.agree ? "good" : "muted"} title={g.detail}>
              <b>{yesNo(g.agree)}</b> {g.statement}
              {g.checked ? ` (${g.checked} compared)` : ""}
              {g.agree === false && g.detail ? <div className="space-detail">{g.detail}</div> : null}
            </li>
          ))}
        </ul>
        {model.stairs.length > 0 && <h3>Stairs</h3>}
        {model.stairs.map((s) => (
          <div key={s.room} className="space-stair">
            <b>{s.room}</b>: {s.layout === "u" ? `U-shaped, turning ${s.turn}` : s.layout}, flights of{" "}
            {s.flights.join(" and ")} risers; risers {s.riser_mm} mm, goings {s.going_mm} mm, stride {s.comfort_mm} mm,
            headroom {s.headroom_mm ?? "open"} mm; opening {s.opening_m2} m²
            {s.diagnostics.length > 0 && <div className="bad">Pascal: {s.diagnostics.join(", ")}</div>}
          </div>
        ))}
        <h3>
          Findings {review.length > 0 ? `(${review.length} to review)` : ""}
        </h3>
        {model.findings.length === 0 && <p className="muted">Nothing found.</p>}
        <ul className="space-findings">
          {model.findings.map((f, i) => (
            <li key={i} className={f.severity === "review" ? "bad" : "muted"}>
              <span className="space-source">{f.source === "pascal" ? "Pascal" : "Platform"}</span> {f.message}
            </li>
          ))}
        </ul>
        <h3>Rooms</h3>
        <table className="space-rooms">
          <thead>
            <tr>
              <th>Room</th>
              <th>Level</th>
              <th>Clear height</th>
              <th>Volume</th>
              <th>Walked to</th>
            </tr>
          </thead>
          <tbody>
            {model.spaces.map((sp) => {
              const w = model.walks.find((x) => x.room === sp.room);
              return (
                <tr key={sp.room}>
                  <td>{sp.name}</td>
                  <td>{sp.level}</td>
                  <td>{sp.clear_height_mm === null ? "open" : `${sp.clear_height_mm} mm`}</td>
                  <td>{sp.volume_m3 === null ? "" : `${sp.volume_m3} m³`}</td>
                  <td>{w ? `Pascal ${w.pascal === null ? "–" : w.pascal ? "yes" : "no"}, ours ${w.ours === null ? "–" : w.ours ? "yes" : "no"}` : ""}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </aside>
    </div>
  );
}
