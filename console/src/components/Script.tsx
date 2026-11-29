import type { CadScript } from "../types";

// Block 4's CadQuery script, read-only, with its named parameters (plan Phase 6 console "script
// editor"; AC-P6-07). Clicking a parameter highlights the dimension it came from on the drawing
// (AC-P6-06). Values are changed through "Try another thickness", which starts a new run; a free
// script editor is not built.

type Props = {
  script: CadScript;
  /** The file the drawing workspace shows: only locators on it can be highlighted there. */
  drawingFile: string | null;
  selectedKey: string | null;
  onTrace: (key: string, handles: Set<string>) => void;
};

function sig(v: number | string): string {
  const n = Number(v);
  if (typeof v === "string" && !Number.isFinite(n)) return v;
  return n === 0 || !Number.isFinite(n) ? String(n) : Number(n.toPrecision(4)).toString();
}

export function ScriptView({ script, drawingFile, selectedKey, onTrace }: Props) {
  const selected = selectedKey?.startsWith("script.") ? selectedKey.slice("script.".length) : null;
  const word = selected ? new RegExp(`\\b${selected.replace(/[^\w]/g, "")}\\b`) : null;
  const lines = script.code.split("\n");

  return (
    <div className="script">
      <ul className="params script-params" aria-label="Script parameters">
        {script.parameters.map((p) => {
          const handle = p.source.handle && (!drawingFile || p.source.file_id === drawingFile) ? p.source.handle : null;
          const key = `script.${p.name}`;
          return (
            <li key={p.name}>
              <button
                className={`param${selectedKey === key ? " is-selected" : ""}`}
                aria-pressed={selectedKey === key}
                disabled={!handle}
                title={handle ? `Highlight entity ${handle} on the drawing` : "No source on the drawing"}
                onClick={() => handle && onTrace(key, new Set([handle]))}
              >
                <span className="param-name">{p.name}</span>
                <span className="param-value">
                  {sig(p.value)}
                  {p.unit ? ` ${p.unit}` : ""}
                  {p.comment?.includes("OVERRIDDEN") && <span className="badge badge-changed">changed</span>}
                </span>
                <span className="param-source">{handle ? `entity ${handle}` : "not on the drawing"}</span>
              </button>
            </li>
          );
        })}
      </ul>
      <details>
        <summary>
          Script ({script.language}, {lines.length} lines, read-only)
        </summary>
        <pre className="code" aria-label="Generated script">
          {lines.map((l, i) => (
            <span key={i} className={word && word.test(l) ? "code-line is-hit" : "code-line"}>
              <span className="code-no" aria-hidden="true">
                {i + 1}
              </span>
              {l}
              {"\n"}
            </span>
          ))}
        </pre>
      </details>
    </div>
  );
}
