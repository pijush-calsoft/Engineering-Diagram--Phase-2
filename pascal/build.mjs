// Builds the adapter (src/service.mjs) and the Pascal source it runs (vendor/, stage D8, OD-91) into one
// Node module, dist/service.mjs. Pascal's packages are TypeScript written for a bundler (imports without
// extensions); rolldown, the bundler the console's Vite already installs, compiles and joins them.
import { rolldown } from "../console/node_modules/rolldown/dist/index.mjs";

const bundle = await rolldown({
  input: "src/service.mjs",
  platform: "node",
  // The browser-only parts of Pascal's core (stores, IndexedDB, three.js scenes) are never called here.
  external: [/^three(\/|$)/, /^react(\/|$)/, "idb-keyval"],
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
