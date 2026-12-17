// Builds the adapter (src/service.mjs) and the Pascal source it runs (vendor/, stage D8, OD-91) into one
// Node module, dist/service.mjs. Pascal's packages are TypeScript written for a bundler (imports without
// extensions); rolldown, the bundler the console's Vite already installs, compiles and joins them.
import { existsSync, readFileSync } from "node:fs";
import { rolldown } from "../console/node_modules/rolldown/dist/index.mjs";

// Pascal's packages import one another by name (@pascal-app/core, its subpaths): each resolves to the
// vendored source through the package's own exports map, so one copy of core is built (stage D9).
const VENDOR = new URL("./vendor/", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const exportsOf = (pkg) => JSON.parse(readFileSync(`${VENDOR}${pkg}/package.json`, "utf8")).exports ?? {};
const pascalVendor = {
  name: "pascal-vendor",
  resolveId(id) {
    const m = /^@pascal-app\/(core|ifc-converter)(\/.*)?$/.exec(id);
    if (!m) return null;
    const entry = exportsOf(m[1])[`.${m[2] ?? ""}`];
    const target = typeof entry === "string" ? entry : (entry?.import ?? entry?.default);
    const base = target
      ? `${VENDOR}${m[1]}/${target.replace(/^\.\/dist\//, "src/").replace(/\.js$/, "")}`
      : `${VENDOR}${m[1]}/src${m[2] ?? "/index"}`;
    for (const ext of ["", ".ts", ".tsx", "/index.ts"]) if (existsSync(base + ext) && !base.endsWith("/src")) return base + ext;
    return null;
  },
};

const bundle = await rolldown({
  input: "src/service.mjs",
  platform: "node",
  // The browser-only parts of Pascal's core (stores, IndexedDB, three.js scenes) are never called here.
  // web-ifc loads its WebAssembly from its own folder at run time, so it stays a package of its own.
  external: [/^three(\/|$)/, /^react(\/|$)/, "idb-keyval", "web-ifc"],
  plugins: [pascalVendor],
  logLevel: "warn",
  // Their tsconfig extends a monorepo package that is not vendored; it holds no path aliases, so none is read.
  tsconfig: false,
  // Pascal marks its React stores 'use client' for Next.js; nothing here renders, so the mark is moot.
  onLog(level, log, handler) {
    if (log.code !== "MODULE_LEVEL_DIRECTIVE" && log.code !== "INEFFECTIVE_DYNAMIC_IMPORT") handler(level, log);
  },
});
await bundle.write({ file: "dist/service.mjs", format: "esm", sourcemap: true });
await bundle.close();
console.log("built dist/service.mjs");
