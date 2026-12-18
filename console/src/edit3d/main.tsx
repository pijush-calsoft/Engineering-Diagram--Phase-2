import "@fontsource-variable/inter/wght.css";
import "./edit3d.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { EditView } from "../components/EditView";

// Stage D9 (OD-92): Pascal's editor in a page of its own, shown in a frame on the console's "Edit in 3D"
// surface. Its styles (Tailwind, with Tailwind's reset) and the console's never meet, and its menus, which
// open at the page's root, stay inside the frame. The page tells the console when a change run starts.
const runId = new URLSearchParams(location.search).get("run");

function accepted(id: string) {
  if (window.parent !== window) window.parent.postMessage({ type: "edp-edit3d-accepted", runId: id }, location.origin);
  else location.assign(`/?run=${encodeURIComponent(id)}`);
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {runId ? <EditView runId={runId} onAccepted={accepted} /> : <p className="edit-3d-note">No run given.</p>}
  </StrictMode>,
);
