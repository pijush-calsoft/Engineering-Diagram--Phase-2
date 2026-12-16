# Vendored: Pascal Editor

| | |
|---|---|
| Source | https://github.com/pascalorg/editor |
| Commit | `d1b6ab781218f73050a9439492c125f069ca9118` (packages at 1.1.6) |
| Licence | MIT, (c) Pascal Group Inc. and contributors: [LICENSE](LICENSE), kept as received |
| Decision | OD-91 (stage D8) |

## What is here

- `core/`: `packages/core` of the Pascal monorepo: `src/` without its tests (`*.test.ts`), fixtures
  (`__fixtures__`) and benchmarks (`__bench__`), with its `package.json` and `tsconfig.json`.
- `viewer/`: `packages/viewer` (the 3D viewer, React Three Fiber on three.js WebGPU): `src/` and its
  `package.json`, without tests, fixtures and benchmarks. The console builds it from here (its Vite config
  points `@pascal-app/core` and `@pascal-app/viewer` at these folders).

Pascal's bundled assets (3D models, textures, icons, sounds, the demo scene; see their `ASSETS.md`) are
**not** MIT and are not copied. Pascal's hosted services (editor.pascal.app, Architect, photo-to-scene)
are never used for designs on this platform.

## How it is built

Core: `../build.mjs` compiles `../src/service.mjs` with the vendored TypeScript into `../dist/service.mjs`
(rolldown, from the console's install). The runtime packages core needs (zod, polygon-clipping, and the
rest of its `dependencies`) come from `../node_modules`, installed through the published
`@pascal-app/core` of the same version.

## Our changes to their code

Every change is listed here, file by file, with the reason, so an upgrade can apply it again.

| File | Change | Why |
|---|---|---|
| `core/tsconfig.json` | Self-contained compiler options (React JSX, ES2022, bundler resolution) instead of extending `@pascal/typescript-config/react-library.json` | That shared config lives in their monorepo, which is not vendored; the console's Vite reads this file |
| `viewer/src/lib/viewer-config.ts` | Default asset, sound and icon base `/pascal-assets` (was `https://editor.pascal.app`); Draco and Basis decoders from `/pascal-assets/` (were Google's and jsDelivr's CDNs) | The platform never uses Pascal's hosted services or third-party CDNs for client designs (OD-91) |

## Upgrading

Copy the same paths from the new commit over `core/`, apply the changes listed above again, update the
commit here and in `../src/service.mjs`, then run `npm test` in `pascal/`.
