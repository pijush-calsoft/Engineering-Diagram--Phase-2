// The platform's adapter to Pascal Editor's core (stage D8, OD-91).
//
// The Python blocks write a building as a Pascal scene (flat nodes, metres, Y up, plan points [x, z]);
// this runs Pascal's own code on it: the node schemas, stair sizing and measurement (risers, goings,
// comfort, headroom), the opening a stair needs in the floor above, and polygon booleans. What Pascal
// does not check, and a floor plan needs, is added here on Pascal's helpers: rooms standing over rooms
// (wet over habitable, wet over wet), clear height room by room, and door and window heads under beams.
//
// Pascal Editor: https://github.com/pascalorg/editor, MIT licence, (c) Pascal Group Inc. and
// contributors. Their source is vendored in vendor/core at commit d1b6ab78 (1.1.6), with our changes
// listed in vendor/VENDOR.md; build.mjs compiles it with this file into dist/service.mjs.
//
// Protocol: one JSON request per line on stdin, one JSON reply per line on stdout:
//   {"id": 1, "op": "analyse", "nodes": [...], "settings": {...}}  ->  {"id": 1, "ok": true, "result": {...}}
// or, for one request, `node src/service.mjs <op> < request.json`.

import { createInterface } from "node:readline";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname } from "node:path";
import { convertIfcToPascalWithReport } from "../vendor/ifc-converter/src/index.ts";
import { exportSceneToIfc } from "../vendor/ifc-converter/src/export/index.ts";
import * as P from "../vendor/core/src/index.ts";
import { parseNode } from "../vendor/core/src/schema/index.ts";
import { verifyScene } from "../vendor/core/src/agent-operations/verify-scene.ts";
import {
  buildCirculationGraph,
  circulationLinks,
  reachedFrom,
} from "../vendor/core/src/agent-operations/circulation-graph.ts";
import { syncAutoStairOpenings } from "../vendor/core/src/systems/stair/stair-opening-sync.ts";
import { planStairPreset } from "../vendor/core/src/systems/stair/stair-presets.ts";
import { stairFootprintAABB } from "../vendor/core/src/systems/stair/stair-footprint.ts";

export const PASCAL_CORE_VERSION = "1.1.6";

/** Every node through Pascal's schema: defaults filled in, and what Pascal refuses. */
export function validate(raw) {
  const nodes = {};
  const errors = [];
  for (const r of raw) {
    const res = parseNode(r);
    if (res.success) nodes[r.id] = res.data;
    else
      errors.push({
        id: r.id,
        type: r.type,
        issues: (res.error.issues ?? []).map((i) => `${(i.path ?? []).join(".")}: ${i.message}`),
      });
  }
  return { nodes, errors };
}

const edp = (node) => node?.metadata?.edp ?? {};

/** The scene as Pascal's editor holds it: validated, and each stair's opening cut in the floor it climbs to
 * by Pascal's own rule (syncAutoStairOpenings: the clearance the flight needs, not the whole stair room). */
export function prepare(raw) {
  const { nodes, errors } = validate(raw);
  if (errors.length) return { nodes, errors, cuts: [], shaped: [] };
  const shaped = shapeStairs(nodes);
  const cuts = syncAutoStairOpenings(nodes);
  for (const u of cuts) nodes[u.id] = { ...nodes[u.id], ...u.data };
  return { nodes, errors, cuts, shaped };
}

/** Each stair the plan gives two flights shaped by Pascal's U preset (two flights turning on a half landing
 * as deep as the stair is wide), on whichever side of its room and turning whichever way keeps it inside the
 * room and, of those, one whose opening (cut by Pascal's own rule on a trial copy) leaves floor behind every
 * door into the room upstairs (the plan's ``doors_above``); a stair that fits no way stays as one flight and
 * is reported. */
/** How many of ``doors`` (plan points) the stair's opening would take the floor from: Pascal cuts the opening
 * on a copy of the scene. */
function doorsBlocked(stairId, trial, doors) {
  if (!doors.length) return 0;
  const copy = structuredClone(trial);
  const holes = [];
  for (const u of syncAutoStairOpenings(copy))
    (u.data.holes ?? []).forEach((h, i) => u.data.holeMetadata?.[i]?.stairId === stairId && holes.push(h));
  return doors.filter(([x, z]) => holes.some((h) => P.pointInPolygon(x, z, h))).length;
}

export function shapeStairs(nodes) {
  const out = [];
  for (const stair of Object.values(nodes).filter((n) => n.type === "stair")) {
    const e = edp(stair);
    if (!(e.flights === 2 && e.room_ring)) continue;
    const room = e.room_ring;
    const xs = room.map((p) => p[0]);
    const zs = room.map((p) => p[1]);
    const box = { minX: Math.min(...xs), maxX: Math.max(...xs), minZ: Math.min(...zs), maxZ: Math.max(...zs) };
    // Across the flights: x when the stair climbs along z, z when it climbs along x.
    const acrossX = Math.abs(Math.cos(stair.rotation)) > 0.5;
    const tried = [];
    const fits = [];
    for (const side of [1, -1])
      for (const turn of ["left", "right"]) {
        let plan;
        try {
          plan = planStairPreset(stair, nodes, { layout: "u", turn, landingDepth: Math.max(e.landing ?? 0, stair.width) });
        } catch (err) {
          tried.push(`${turn}: ${err.message}`);
          continue;
        }
        // Pascal's footprint as planned, then slid across the room against one wall or the other.
        const trial = { ...nodes, [plan.stair.id]: plan.stair };
        for (const seg of plan.segments) trial[seg.id] = seg;
        const f0 = stairFootprintAABB(plan.stair, trial);
        if (!f0) {
          tried.push(`${turn}: no footprint`);
          continue;
        }
        const dx = acrossX ? (side > 0 ? box.maxX - f0.maxX : box.minX - f0.minX) : 0;
        const dz = acrossX ? 0 : side > 0 ? box.maxZ - f0.maxZ : box.minZ - f0.minZ;
        const p = plan.stair.position;
        const placed = { ...plan.stair, position: [p[0] + dx, p[1], p[2] + dz] };
        trial[placed.id] = placed;
        const f = stairFootprintAABB(placed, trial);
        const inside = f && f.minX >= box.minX - 1e-6 && f.maxX <= box.maxX + 1e-6 && f.minZ >= box.minZ - 1e-6 &&
          f.maxZ <= box.maxZ + 1e-6;
        if (!inside) {
          tried.push(`${turn} on side ${side}: outside the room`);
          continue;
        }
        for (const id of plan.removeIds) delete trial[id];
        const blocked = doorsBlocked(stair.id, trial, e.doors_above ?? []);
        if (blocked) tried.push(`${turn} on side ${side}: opening behind ${blocked} door(s) upstairs`);
        fits.push({ plan, placed, turn, blocked });
      }
    const pick = fits.find((f) => !f.blocked) ?? fits[0];
    if (pick) {
      const { plan, placed, turn, blocked } = pick;
      for (const id of plan.removeIds) delete nodes[id];
      for (const seg of plan.segments) nodes[seg.id] = { ...seg, metadata: { edp: { id: e.id } } };
      nodes[placed.id] = placed;
      out.push({ stair: stair.id, edp: e, layout: "u", turn, footprint: plan.footprint, doors_blocked: blocked, tried,
        flights: plan.segments.filter((s) => s.segmentType === "stair")
          .map((s) => ({ risers: s.stepCount, length: s.length })) });
    } else out.push({ stair: stair.id, edp: e, layout: "straight", unfit: tried });
  }
  return out;
}

/** Pascal's stair openings against the rooms the plan set aside for its stairs: the area of each opening
 * that reaches outside them (m²), which is floor taken from a neighbouring room. */
export function openings(nodes) {
  const out = [];
  for (const slab of Object.values(nodes).filter((n) => n.type === "slab")) {
    const planned = edp(slab).planned_holes ?? [];
    (slab.holes ?? []).forEach((hole, i) => {
      const meta = slab.holeMetadata?.[i] ?? {};
      if (meta.source !== "stair") return;
      const own = ring(hole);
      const outside = planned.length ? P.area(P.difference(own, P.union(planned.map(ring)))) : P.area([own]);
      out.push({ slab: slab.id, slab_edp: edp(slab), stair: meta.stairId, stair_edp: edp(nodes[meta.stairId]),
                 polygon: hole, area: P.area([own]), outside_planned: outside });
    });
  }
  return out;
}
const ring = (poly) => ({ outer: poly, holes: [] });

/** Level base heights from the stack: each level's height on top of the one under it. */
function levelBases(nodes) {
  const levels = Object.values(nodes)
    .filter((n) => n.type === "level")
    .sort((a, b) => a.level - b.level);
  const base = new Map();
  let y = 0;
  for (const lv of levels) {
    base.set(lv.id, y + (lv.baseElevation ?? 0));
    y += lv.height ?? 0;
  }
  return { levels, base };
}

function levelOf(nodes, node) {
  let cur = node;
  while (cur && cur.type !== "level") cur = nodes[cur.parentId];
  return cur ?? null;
}

/** Each stair through Pascal's measureStair, and the opening it needs in the slab it climbs to. */
export function stairs(nodes) {
  const { base } = levelBases(nodes);
  const out = [];
  for (const stair of Object.values(nodes).filter((n) => n.type === "stair")) {
    const m = P.measureStair(stair, nodes);
    const to = stair.toLevelId ? nodes[stair.toLevelId] : null;
    const slab = to
      ? Object.values(nodes).find((n) => n.type === "slab" && n.parentId === to.id)
      : null;
    let opening = null;
    if (slab && to) {
      const top = base.get(to.id) + (slab.elevation ?? 0);
      opening = P.stairClearanceOpening(stair, nodes, top - slab.thickness, 0, top);
    }
    out.push({
      id: stair.id,
      edp: edp(stair),
      total_rise: m.totalRise,
      riser_count: m.riserCount,
      flights: m.flights.map((f) => ({
        count: f.count,
        rise: f.rise,
        length: f.length,
        width: f.width,
        riser: f.riserHeight,
        going: f.going,
        comfort: f.comfort,
      })),
      targets: m.targets,
      headroom: {
        status: m.headroom.status,
        required: m.headroom.required,
        minimum: m.headroom.minimum,
        obstructions: m.headroom.obstructions.map((o) => ({ ...o, edp: edp(nodes[o.nodeId]) })),
      },
      diagnostics: m.diagnostics,
      opening_needed: opening,
      opening_slab: slab ? { id: slab.id, edp: edp(slab), holes: slab.holes } : null,
    });
  }
  return out;
}

/** Whether the slab's holes cover the opening a stair needs (area of the need left uncovered, m²). */
function uncovered(need, holes) {
  if (!need || !need.length) return 0;
  const needed = P.union(need.map(ring));
  const cut = holes.length ? P.union(holes.map(ring)) : [];
  const left = cut.length ? P.difference(needed, cut) : needed;
  return P.area(left);
}

/** Rooms (zones) over rooms on the level under them, with the plan area they share. */
export function stacks(nodes, minOverlap = 0.5) {
  const { levels } = levelBases(nodes);
  const zonesOn = (lv) => Object.values(nodes).filter((n) => n.type === "zone" && n.parentId === lv.id);
  const out = [];
  for (let i = 1; i < levels.length; i++) {
    for (const up of zonesOn(levels[i]))
      for (const low of zonesOn(levels[i - 1])) {
        const shared = P.area(P.intersection(ring(up.polygon), ring(low.polygon)));
        if (shared >= minOverlap)
          out.push({ upper: up.id, lower: low.id, upper_edp: edp(up), lower_edp: edp(low), overlap: shared });
      }
  }
  return out;
}

/** Clear height of each room: from its floor's top to the underside of the slab over it, at its centre. */
export function clearHeights(nodes) {
  const { levels, base } = levelBases(nodes);
  const slabOn = (lv) => Object.values(nodes).filter((n) => n.type === "slab" && n.parentId === lv.id);
  const out = [];
  levels.forEach((lv, i) => {
    const above = levels[i + 1];
    for (const z of Object.values(nodes).filter((n) => n.type === "zone" && n.parentId === lv.id)) {
      const floor = base.get(lv.id) + Math.max(0, ...slabOn(lv).map((s) => s.elevation ?? 0));
      const xs = z.polygon.map((p) => p[0]);
      const zs = z.polygon.map((p) => p[1]);
      const c = [(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...zs) + Math.max(...zs)) / 2];
      let ceiling = null;
      for (const s of above ? slabOn(above) : []) {
        if (!P.pointInPolygon(c[0], c[1], s.polygon) || s.holes.some((h) => P.pointInPolygon(c[0], c[1], h))) continue;
        const under = base.get(above.id) + (s.elevation ?? 0) - s.thickness;
        ceiling = ceiling === null ? under : Math.min(ceiling, under);
      }
      if (ceiling === null) {
        const roof = Object.values(nodes).find((n) => n.type === "slab" && edp(n).roof && edp(n).over === lv.level);
        if (roof) ceiling = base.get(lv.id) + (lv.height ?? 0) + (roof.elevation ?? 0) - roof.thickness;
      }
      const area = P.area([ring(z.polygon)]);
      out.push({
        zone: z.id,
        edp: edp(z),
        floor,
        ceiling,
        clear: ceiling === null ? null : ceiling - floor,
        area,
        volume: ceiling === null ? null : area * (ceiling - floor),
      });
    }
  });
  return out;
}

/** A dropped beam hangs under its slab: the head of a door or window in a wall along it stays under it. */
export function headsUnderBeams(nodes) {
  const { base } = levelBases(nodes);
  const out = [];
  const beams = Object.values(nodes).filter((n) => n.type === "beam");
  for (const b of beams) {
    const lv = levelOf(nodes, b);
    if (!lv) continue;
    const soffit = (b.topElevation ?? lv.height ?? 0) - b.depth;
    const [bx0, bz0] = b.start;
    const [bx1, bz1] = b.end;
    const bl = Math.hypot(bx1 - bx0, bz1 - bz0) || 1;
    for (const w of Object.values(nodes).filter((n) => n.type === "wall" && n.parentId === lv.id)) {
      const wl = Math.hypot(w.end[0] - w.start[0], w.end[1] - w.start[1]) || 1;
      for (const id of w.children ?? []) {
        const o = nodes[id];
        if (!o || (o.type !== "door" && o.type !== "window")) continue;
        const t = o.position[0] / wl;
        const c = [w.start[0] + t * (w.end[0] - w.start[0]), w.start[1] + t * (w.end[1] - w.start[1])];
        const u = ((c[0] - bx0) * (bx1 - bx0) + (c[1] - bz0) * (bz1 - bz0)) / bl ** 2;
        const d = Math.abs((bx1 - bx0) * (c[1] - bz0) - (bz1 - bz0) * (c[0] - bx0)) / bl;
        if (u < 0 || u > 1 || d > (w.thickness ?? 0.1) / 2 + 1e-3) continue;
        const head = o.position[1] + o.height / 2;
        out.push({ beam: b.id, opening: o.id, wall: w.id, beam_edp: edp(b), opening_edp: edp(o), head, soffit,
                   level_base: base.get(lv.id) });
      }
    }
  }
  return out;
}

export function analyse(req) {
  const { nodes, errors, shaped } = prepare(req.nodes);
  const st = errors.length ? [] : stairs(nodes);
  for (const s of st) s.opening_uncovered = s.opening_slab ? uncovered(s.opening_needed, s.opening_slab.holes) : null;
  return {
    pascal_core: PASCAL_CORE_VERSION,
    errors,
    shaped: errors.length ? [] : shaped,
    nodes: Object.keys(nodes).length,
    stairs: st,
    stacks: errors.length ? [] : stacks(nodes, req.settings?.min_overlap_m2 ?? 0.5),
    clear_heights: errors.length ? [] : clearHeights(nodes),
    heads_under_beams: errors.length ? [] : headsUnderBeams(nodes),
    openings: errors.length ? [] : openings(nodes),
    verify: errors.length ? null : verifyScene(nodes, {}, { activeLevelId: null }).result,
    circulation: errors.length ? null : circulationOf(nodes),
    // The scene as Pascal holds it after its own steps (stairs shaped, openings cut), for viewers.
    scene: errors.length ? null : Object.values(nodes),
  };
}

/** Pascal's own self-check of a scene (verify_scene): rooms the walls do not close, storeys with no
 * stair, openings off their wall, stairs off their slab, blocked doors, and every field a schema refuses. */
export function verify(req) {
  const { nodes } = prepare(req.nodes);
  return verifyScene(nodes, req.input ?? {}, { activeLevelId: null }).result;
}

/** Pascal's walking graph: spaces joined by doors, openings, stairs and lifts, and what the outside reaches. */
export function circulation(req) {
  return circulationOf(prepare(req.nodes).nodes);
}

function circulationOf(nodes) {
  const g = buildCirculationGraph(nodes);
  const reached = reachedFrom(circulationLinks(g), ["outside"]);
  return {
    nodes: [...g.nodes.entries()].map(([id, n]) => ({ ...n, id, edp: edp(nodes[n.sourceId]), reached: reached.has(id) })),
    edges: g.edges.map((e) => ({ ...e, edp: e.sourceId ? edp(nodes[e.sourceId]) : undefined })),
    issues: g.issues,
    unmeasured_entrances: g.unmeasuredEntrances,
  };
}

/** The rooms Pascal's editor finds from a scene's walls, level by level (its space detection, which runs
 * whenever walls change in the editor): each room's outline (Pascal's plan points). Stage D9, OD-92. */
export function detectRooms(req) {
  const nodes = Object.values(validate(req.nodes).nodes);
  const levels = nodes.filter((n) => n.type === "level");
  const out = {};
  for (const level of levels) {
    const walls = nodes.filter((n) => n.type === "wall" && n.parentId === level.id);
    if (!walls.length) continue;
    out[level.id] = P.detectSpacesForLevel(level.id, walls).roomPolygons;
  }
  return { rooms: out };
}

export function sizeStair(req) {
  return P.planStairSizing(req.rise, { targets: req.targets ?? {} });
}

/** The scene as an IFC file (IFC4, STEP text), by Pascal's exporter (stage D9, OD-92). ``timestamp`` (ISO)
 * fixes the header time, so the same scene gives the same file. */
export function ifcExport(req) {
  const { nodes, errors } = validate(req.nodes);
  if (errors.length) return { ifc: null, errors };
  const ifc = exportSceneToIfc({
    nodes,
    projectName: req.name ?? "Floor plan",
    timestamp: req.timestamp ? new Date(req.timestamp) : new Date(0),
    excludedNodeTypes: req.excluded ?? [],
  });
  return { ifc, errors: [] };
}

const WEB_IFC = dirname(createRequire(import.meta.url).resolve("web-ifc")) + "/";

/** An IFC file (base64) as a Pascal scene, by Pascal's converter on web-ifc, with what it had to skip. */
export async function ifcImport(req) {
  const bytes = new Uint8Array(Buffer.from(req.data_b64, "base64"));
  const { scene, report } = await convertIfcToPascalWithReport(bytes, undefined, { wasmPath: WEB_IFC });
  return { scene, report };
}

const OPS = { analyse, validate: (r) => {
  const { nodes, errors } = validate(r.nodes);
  return { errors, nodes: r.normalised ? nodes : undefined };
}, size_stair: sizeStair, verify, circulation, ifc_export: ifcExport, ifc_import: ifcImport,
  detect_rooms: detectRooms };

async function answer(req) {
  const op = OPS[req.op];
  if (!op) return { id: req.id, ok: false, error: `unknown op ${req.op}` };
  try {
    return { id: req.id, ok: true, result: await op(req) };
  } catch (e) {
    return { id: req.id, ok: false, error: e instanceof Error ? e.message : String(e) };
  }
}

const main = process.argv[1]?.replace(/\\/g, "/").endsWith("/service.mjs") && import.meta.url.endsWith("/service.mjs");
if (main) {
  // Stdout carries the replies, one JSON line each: anything Pascal or web-ifc logs goes to stderr.
  for (const k of ["log", "info", "debug"]) console[k] = (...args) => console.error(...args);
  if (process.argv[2]) {
    const req = JSON.parse(readFileSync(0, "utf8"));
    process.stdout.write(JSON.stringify(await answer({ ...req, op: process.argv[2] })) + "\n");
  } else {
    // One request at a time, answered in order (an IFC import awaits web-ifc).
    const rl = createInterface({ input: process.stdin });
    let queue = Promise.resolve();
    rl.on("line", (line) => {
      if (!line.trim()) return;
      let req;
      try {
        req = JSON.parse(line);
      } catch {
        process.stdout.write(JSON.stringify({ ok: false, error: "not JSON" }) + "\n");
        return;
      }
      queue = queue.then(async () => process.stdout.write(JSON.stringify(await answer(req)) + "\n"));
    });
  }
}
