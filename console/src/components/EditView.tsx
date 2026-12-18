import { useCallback, useEffect, useRef, useState } from "react";
import { useScene } from "@pascal-app/core";
import { Editor } from "@pascal-app/editor";
import { api } from "../api";
import { pascalReady } from "../pascalBoot";
import type { PascalSceneGraph, SceneReply } from "../types";
import { Card } from "./Proposals";

// Stage D9 (OD-92): the plan edited in 3D in Pascal Editor's own editor (vendored in ../pascal/vendor, MIT):
// walls, doors, windows, rooms and stairs are moved with Pascal's tools. Nothing is saved to the plan until
// the person checks the edit: the scene is read back into a plan and disposed of by the engine of stage D7,
// as the person's own change (R1-R4: an edit that changes nothing, touches a fixed value, does not make a
// valid plan or fails the cross-checks is rejected; one that gives up a must-requirement is referred). An
// edit that is not rejected can be accepted: a change run reads the scene and checks it like any plan.

type Props = { runId: string; reviewer?: string; onAccepted: (runId: string) => void };

/** The scene as it stands in Pascal's store: what the person sees, edits included. */
function current(): PascalSceneGraph {
  const { nodes, rootNodeIds } = useScene.getState();
  return { nodes: nodes as PascalSceneGraph["nodes"], rootNodeIds };
}

const DECISION = { approved: "Approved", referred: "For your decision", rejected: "Rejected" } as const;

// The reviewer is named as in the proposals view (stage D7) until the console has sign-in.
export function EditView({ runId, reviewer = "architect", onAccepted }: Props) {
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [reply, setReply] = useState<SceneReply | null>(null);
  const [locked, setLocked] = useState("");
  const loaded = useRef<PascalSceneGraph | null>(null);

  useEffect(() => {
    let live = true;
    Promise.all([pascalReady(), api.scene(runId)])
      .then(([, scene]) => {
        if (!live) return;
        loaded.current = scene;
        setReady(true);
      })
      .catch((e) => live && setError((e as Error).message));
    return () => {
      live = false;
    };
  }, [runId]);

  // Pascal's editor saves on its own (autosave); the console keeps the edit in the page until it is checked.
  const onLoad = useCallback(async () => loaded.current, []);
  const onSave = useCallback(async () => {}, []);
  const onDirty = useCallback(() => {
    setDirty(true);
    setReply(null);
  }, []);

  const keys = locked.split(",").map((k) => k.trim()).filter(Boolean);
  const check = async () => {
    setBusy(true);
    setError(null);
    try {
      setReply(await api.sceneCheck(runId, current(), keys));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const accept = async () => {
    setBusy(true);
    setError(null);
    try {
      const got = await api.sceneAccept(runId, current(), keys, reviewer);
      if (got.run_id) onAccepted(got.run_id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (error && !ready) return <p className="edit-3d-note">Cannot edit in 3D: {error}</p>;
  if (!ready) return <p className="edit-3d-note">Loading Pascal's editor…</p>;
  const d = reply?.disposition;
  return (
    <div className="edit-3d">
      <div className="edit-3d-stage">
        <Editor
          layoutVersion="v2"
          projectId={`edp-${runId}`}
          projectName={`Run ${runId}`}
          onLoad={onLoad}
          onSave={onSave}
          onDirty={onDirty}
          guardAgainstSceneWipe
        />
      </div>
      <aside className="edit-3d-panel" aria-label="Send the edit to the plan">
        <h3>Edit in 3D</h3>
        <p className="muted">
          Move walls, doors, windows, rooms and stairs with Pascal's tools. Then check the edit: the engine reads it
          back into the plan and judges it as your own change.
        </p>
        <label>
          Keep fixed (brief keys, comma-separated)
          <input value={locked} onChange={(e) => setLocked(e.target.value)} placeholder="footprint.width, levels" />
        </label>
        <div className="edit-3d-actions">
          <button onClick={check} disabled={busy}>
            {busy && !reply ? "Checking…" : dirty ? "Check the edit" : "Check"}
          </button>
          <a className="link" href={api.planIfcUrl(runId)} download>
            Download IFC
          </a>
        </div>
        {error && <p className="error">{error}</p>}
        {reply && d && (
          <>
            <p className={`proposal-decision ${d.decision}`}>{DECISION[d.decision]}</p>
            {(reply.added.length > 0 || reply.removed.length > 0) && (
              <p className="muted">
                {reply.added.length > 0 && <>Added: {reply.added.join(", ")}. </>}
                {reply.removed.length > 0 && <>Removed: {reply.removed.join(", ")}.</>}
              </p>
            )}
            {d.changes.length > 0 && (
              <ul className="edit-3d-changes" aria-label="Changes">
                {d.changes.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
            )}
            <ul className="proposals">
              <Card d={d} />
            </ul>
            {reply.flags.filter((f) => f.severity !== "info").length > 0 && (
              <details>
                <summary>Reading the scene back</summary>
                <ul>
                  {reply.flags.filter((f) => f.severity !== "info").map((f, i) => (
                    <li key={i}>
                      <code>{f.code}</code> {f.message}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            {d.decision !== "rejected" && (
              <button onClick={accept} disabled={busy}>
                {busy ? "Starting…" : "Accept as a change"}
              </button>
            )}
          </>
        )}
      </aside>
    </div>
  );
}
