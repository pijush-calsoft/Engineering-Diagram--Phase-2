import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

// Pascal Editor's packages (core, viewer, nodes) are vendored as source in ../pascal/vendor (stage D8,
// OD-91, MIT). Their imports name the published packages and their subpaths (`@pascal-app/core/schema`);
// this resolves each through the package's own export map onto the vendored source, so the console builds
// their code, with our changes (../pascal/vendor/VENDOR.md), and not a published copy.
const VENDOR = fileURLToPath(new URL("../pascal/vendor/", import.meta.url));
const ROOT = fileURLToPath(new URL("./", import.meta.url));
const slash = (p: string) => p.replace(/\\/g, "/");
const SHIMS = `${ROOT}src/shims/`;

// Pascal's editor (stage D9, OD-92) is written for Next.js and two online services. Each such import is
// answered by a stand-in in src/shims (recorded in ../pascal/vendor/VENDOR.md): next/image draws local images
// only, Iconify's online icons become Lucide's, and PDF export (pdfkit) and AI geometry scripts are not shipped.
const STAND_INS: [RegExp, string][] = [
  [/^next\/image$/, "next-image.tsx"],
  [/^next\/dist\/shared\/lib\/(image-config|image-config-context\.shared-runtime|match-remote-pattern)$/, "next-image-config.ts"],
  [/^@iconify\/react$/, "iconify.tsx"],
  [/^(pdfkit|blob-stream)(\/.*)?$/, "unavailable.ts"],
  [/^@pascal-app\/geometry-script(\/.*)?$/, "no-geometry-scripts.ts"],
];

function pascalVendor(): Plugin {
  const maps = new Map<string, Record<string, unknown>>();
  const exportsOf = (pkg: string) => {
    if (!maps.has(pkg)) maps.set(pkg, JSON.parse(readFileSync(`${VENDOR}${pkg}/package.json`, "utf8")).exports);
    return maps.get(pkg)!;
  };
  return {
    name: "pascal-vendor",
    enforce: "pre",
    async resolveId(id, importer, options) {
      const shim = STAND_INS.find(([re]) => re.test(id));
      if (shim && importer && slash(importer).startsWith(slash(VENDOR))) return `${SHIMS}${shim[1]}`;
      const m = /^@pascal-app\/(core|viewer|nodes|editor)(\/.*)?$/.exec(id);
      if (!m) {
        // Their other imports (react, three, zustand...) are the console's packages: one copy of each.
        const bare = !/^[./\0]/.test(id) && !/^[A-Za-z]:/.test(id);
        if (bare && importer && slash(importer).startsWith(slash(VENDOR)))
          return this.resolve(id, `${ROOT}index.html`, { ...options, skipSelf: true });
        return null;
      }
      const entry = exportsOf(m[1])[`.${m[2] ?? ""}`] as { import?: string } | string | undefined;
      const target = typeof entry === "string" ? entry : entry?.import;
      // A path the package does not export (the console takes nodes' render definitions without their
      // editor panels): its source file of that name.
      const base = target
        ? `${VENDOR}${m[1]}/${target.replace(/^\.\/dist\//, "src/").replace(/\.js$/, "")}`
        : `${VENDOR}${m[1]}/src${m[2] ?? "/index"}`;
      if (/\.tsx?$/.test(base) && existsSync(base)) return base; // the editor exports its source files by name
      for (const ext of [".ts", ".tsx", "/index.ts", "/index.tsx"]) if (existsSync(base + ext)) return base + ext;
      return null;
    },
  };
}

// The console API runs on 127.0.0.1:8765 (python -m edp_orchestrator.server).
export default defineConfig({
  // Tailwind styles only the 3D editor's page (edit3d.html, stage D9): its stylesheet is the one that imports it.
  plugins: [pascalVendor(), react(), tailwindcss()],
  // The editor reads Next.js's public settings; the console has none of them (the page's origin is used).
  define: Object.fromEntries(
    ["NEXT_PUBLIC_APP_URL", "NEXT_PUBLIC_VERCEL_ENV", "NEXT_PUBLIC_VERCEL_URL",
     "NEXT_PUBLIC_VERCEL_PROJECT_PRODUCTION_URL", "PORT", "__NEXT_IMAGE_OPTS"].map((k) => [`process.env.${k}`, "undefined"]),
  ),
  server: { proxy: { "/api": "http://127.0.0.1:8765" }, fs: { allow: [".", VENDOR] } },
  build: {
    target: "es2022",
    chunkSizeWarningLimit: 8000,
    // The console, and Pascal's editor in a page of its own (stage D9).
    rollupOptions: { input: { main: `${ROOT}index.html`, edit3d: `${ROOT}edit3d.html` } },
  },
  // Pascal's geometry runs in web workers, bundled on their own: they resolve onto the vendored source too.
  worker: { format: "es", plugins: () => [pascalVendor()] },
});
