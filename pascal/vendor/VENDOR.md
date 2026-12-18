# Vendored: Pascal Editor

| | |
|---|---|
| Source | https://github.com/pascalorg/editor |
| Commit | `d1b6ab781218f73050a9439492c125f069ca9118` (packages at 1.1.6) |
| Licence | MIT, (c) Pascal Group Inc. and contributors: [LICENSE](LICENSE), kept as received |
| Decision | OD-91 (stage D8), OD-92 (stage D9: the editor and the IFC converter) |

## What is here

- `core/`: `packages/core` of the Pascal monorepo: `src/` without its tests (`*.test.ts`), fixtures
  (`__fixtures__`) and benchmarks (`__bench__`), with its `package.json` and `tsconfig.json`.
- `viewer/`: `packages/viewer` (the 3D viewer, React Three Fiber on three.js WebGPU): `src/` and its
  `package.json`, without tests, fixtures and benchmarks. The console builds it from here (its Vite config
  points `@pascal-app/core` and `@pascal-app/viewer` at these folders).
- `nodes/`: `packages/nodes` (the built-in node kinds, their renderers and editor panels): `src/` and its
  `package.json`, without tests, fixtures and benchmarks.
- `editor/` (stage D9): `packages/editor` (Pascal's editor: tools, panels, the 2D plan, the inspector):
  `src/` and its `package.json`, without tests, fixtures and benchmarks; the PDF export's fonts
  (`lib/floorplan/pdf-fonts`, SIL OFL 1.1, with their licence files) are kept because the source names them,
  though PDF export is not shipped. The console builds it into a page of its own (`console/edit3d.html`).
- `ifc-converter/` (stage D9): `packages/ifc-converter` (IFC to Pascal scene, and scene to IFC4):
  `src/` and its `package.json`, without tests and benchmarks. The adapter builds it; it reads IFC files with
  `web-ifc` (MPL-2.0, from `../node_modules`, installed with the published `@pascal-app/ifc-converter`).

Pascal's bundled assets (3D models, textures, icons, sounds, the demo scene; see their `ASSETS.md`) are
**not** MIT and are not copied. Pascal's hosted services (editor.pascal.app, Architect, photo-to-scene)
are never used for designs on this platform. Pascal's hosted furniture catalog is emptied, its textures
and recorded sounds are switched off, and its panel icons are drawn by the console as plain lettered tiles
(`/icons/*`, served by the console's API).

## How it is built

Core: `../build.mjs` compiles `../src/service.mjs` with the vendored TypeScript into `../dist/service.mjs`
(rolldown, from the console's install). The runtime packages core needs (zod, polygon-clipping, and the
rest of its `dependencies`) come from `../node_modules`, installed through the published
`@pascal-app/core` of the same version. The build resolves `@pascal-app/core` and `@pascal-app/ifc-converter`
imports onto the vendored source (one copy of core); `web-ifc` stays a package of its own, since it loads its
WebAssembly from its own folder.

Editor (stage D9): the console's Vite config resolves `@pascal-app/(core|viewer|nodes|editor)` onto the
vendored source, and answers the editor's imports of Next.js and online services with stand-ins in
`console/src/shims/` (none of them changes Pascal's files):

| Import | Stand-in | Why |
|---|---|---|
| `next/image`, and the three `next/dist/shared/lib` image-config helpers | `next-image.tsx`, `next-image-config.ts`: a plain `<img>` for images the page holds (`data:`, `blob:`); a neutral tile for anything else | The console is a Vite app, not Next.js; Pascal's own icons and thumbnails are not MIT and remote images are never fetched |
| `@iconify/react` | `iconify.tsx`: Lucide icons (already in the console) for `lucide:*` names, the nearest Lucide icon for the ten others the editor names, a dot otherwise | Iconify fetches icons from its online API at run time |
| `pdfkit`, `blob-stream` | `unavailable.ts`: the import fails with a message | PDF export brings LGPL image libraries; the run's report is the PDF |
| `@pascal-app/geometry-script` | `no-geometry-scripts.ts`: the import fails with a message | AI-authored geometry scripts: the console makes no model calls |

Its styles are Tailwind CSS v4 (`tailwindcss`, `@tailwindcss/vite`, `tw-animate-css`, build-time only) with
Pascal's theme (`viewer/src/ui/theme.css`), set up as Pascal's editor app sets them up, in
`console/src/edit3d/edit3d.css`. The editor runs in its own page shown in a frame, so Tailwind's reset and
the console's styles never meet.

## Our changes to their code

Every change is listed here, file by file, with the reason, so an upgrade can apply it again.

| File | Change | Why |
|---|---|---|
| `core/tsconfig.json` | Self-contained compiler options (React JSX, ES2022, bundler resolution) instead of extending `@pascal/typescript-config/react-library.json` | That shared config lives in their monorepo, which is not vendored; the console's Vite reads this file |
| `viewer/src/lib/viewer-config.ts` | Default asset, sound and icon base `/pascal-assets` (was `https://editor.pascal.app`); Draco and Basis decoders from `/pascal-assets/` (were Google's and jsDelivr's CDNs) | The platform never uses Pascal's hosted services or third-party CDNs for client designs (OD-91) |
| `viewer/src/sfx/player.ts` | `loadSounds` returns at once when `sfxBaseUrl` is `""` (D9) | Pascal's recorded sounds are not MIT; the console sets `""` so none is fetched |
| `editor/src/components/ui/item-catalog/catalog-items.tsx` | `CATALOG_ITEMS` is empty (was 333 items on Pascal's hosted storage); the type and `getDefaultCatalogItem` kept (D9) | The furniture models are on Pascal's storage and carry no licence |
| `editor/src/components/editor/index.tsx` | `EDITOR_DEFAULT_RENDER` adds `textures: false` (D9) | Pascal's PBR textures carry no licence and are not shipped |
| `editor/src/components/editor/views/plugins-view.tsx` | The plugin docs link points at the source repository (was `editor.pascal.app/docs`) (D9) | No hosted service |
| `editor/src/lib/utils.ts` | `BASE_URL` is the page's own origin in a browser; the last fallback is `http://localhost:3000` (was `https://editor.pascal.app`) (D9) | No hosted service |
| `editor/src/lib/print-shell-compiler-manifold-core.ts` | No jsDelivr fallback for `manifold-3d` (the constant removed); a host passes its own URL (D9) | No third-party CDN |

## Ported to Python (D10)

Two of Pascal's geometry files are not run but rewritten in Python, with their logic and constants kept, in
`blocks/floorplan/src/edp_floorplan/plangeom.py` (OD-93). An upgrade should compare them again.

| Their file | Ported as | Change |
|---|---|---|
| `core/src/lib/plan-geometry.ts` | `polygon_area`, `polygon_bounds`, `distance_to_segment`, `point_on_segment`, `point_in_polygon`, `polygon_contains_polygon` | Plan coordinates in mm (theirs are metres on x and z) |
| `core/src/lib/door-clearance.ts` | `door_keepout` (their `doorKeepoutFromWall`), `aabbs_overlap` | Constants scaled to mm (clear depth 650, side pad 50, walkway 350); the swing side given by the caller (the room a door opens into) instead of read from the node |

## Upgrading

Copy the same paths from the new commit over `core/`, `viewer/`, `nodes/`, `editor/` and `ifc-converter/`,
apply the changes listed above again, update the commit here and in `../src/service.mjs`, then run
`npm test` in `pascal/` and `npm run build` in `console/` (a new editor import of Next.js or an online
service shows as a build error and needs a stand-in).
