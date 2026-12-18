// Tests for the Pascal adapter (stage D8, OD-91): Pascal's own checks run on a two-storey scene.
import { test } from "node:test";
import assert from "node:assert/strict";
import { analyse, detectRooms, ifcExport, ifcImport, sizeStair, validate } from "../dist/service.mjs";

const FOOT = [[0, 0], [12, 0], [12, -9], [0, -9]];
// A stair flight 4.76 m long in a 1.1 m wide stair room, x 1.45..2.55, z -1..-5.76 (rising towards -z).
const STAIR_ROOM = [[1.45, -0.9], [2.55, -0.9], [2.55, -5.86], [1.45, -5.86]];

function scene({ hole = false, length = 4.76 } = {}) {
  return [
    { id: "site_a", type: "site", parentId: null, children: ["building_a"] },
    { id: "building_a", type: "building", parentId: "site_a", children: ["level_0", "level_1"] },
    { id: "level_0", type: "level", parentId: "building_a", level: 0, height: 3.0,
      children: ["slab_0", "stair_a", "zone_kitchen", "zone_hall0", "wall_a", "beam_a"] },
    { id: "level_1", type: "level", parentId: "building_a", level: 1, height: 3.0,
      children: ["slab_1", "zone_bath", "zone_bed"] },
    { id: "slab_0", type: "slab", parentId: "level_0", polygon: FOOT, elevation: 0, thickness: 0.2 },
    { id: "slab_1", type: "slab", parentId: "level_1", polygon: FOOT, elevation: 0, thickness: 0.2,
      holes: hole ? [STAIR_ROOM] : [] },
    { id: "stair_a", type: "stair", parentId: "level_0", position: [2, 0, -1], rotation: Math.PI, width: 1.1,
      stepCount: 17, fromLevelId: "level_0", toLevelId: "level_1", children: ["sseg_a"],
      metadata: { edp: { room: "L0.STAIR" } } },
    { id: "sseg_a", type: "stair-segment", parentId: "stair_a", segmentType: "stair", width: 1.1, length,
      height: 3.0, stepCount: 17 },
    { id: "zone_kitchen", type: "zone", parentId: "level_0", name: "Kitchen", polygon: [[4, 0], [8, 0], [8, -4], [4, -4]],
      metadata: { edp: { room: "L0.KIT", wet: false, habitable: true } } },
    { id: "zone_hall0", type: "zone", parentId: "level_0", name: "Hall", polygon: [[8, 0], [12, 0], [12, -4], [8, -4]],
      metadata: { edp: { room: "L0.HALL", wet: false, habitable: false } } },
    { id: "zone_bath", type: "zone", parentId: "level_1", name: "Bathroom", polygon: [[5, 0], [8, 0], [8, -3], [5, -3]],
      metadata: { edp: { room: "L1.BATH", wet: true, habitable: false } } },
    { id: "zone_bed", type: "zone", parentId: "level_1", name: "Bedroom", polygon: [[8, 0], [12, 0], [12, -4], [8, -4]],
      metadata: { edp: { room: "L1.BED", wet: false, habitable: true } } },
    { id: "wall_a", type: "wall", parentId: "level_0", start: [4, -4], end: [12, -4], thickness: 0.1, height: 2.8,
      children: ["window_a"] },
    { id: "window_a", type: "window", parentId: "wall_a", wallId: "wall_a", position: [2, 1.65, 0], width: 1.2, height: 1.5 },
    { id: "beam_a", type: "beam", parentId: "level_0", start: [4, -4], end: [12, -4], width: 0.2, depth: 0.4 },
  ];
}

test("Pascal sizes a 3 m storey's stair: 17 risers, 0.28 m goings, 4.76 m long", () => {
  const s = sizeStair({ rise: 3.0 });
  assert.equal(s.stepCount, 17);
  assert.ok(Math.abs(s.going - 0.28) < 1e-9 && Math.abs(s.length - 4.76) < 1e-9);
});

test("every node passes Pascal's schema, and a broken one is named", () => {
  assert.deepEqual(validate(scene()).errors, []);
  const bad = validate([{ id: "wall_x", type: "wall", parentId: null, start: [0, 0] }]);
  assert.equal(bad.errors.length, 1);
  assert.equal(bad.errors[0].id, "wall_x");
});

test("with no opening the slab over the flight cuts the headroom, and Pascal names the opening it needs", () => {
  const r = analyse({ nodes: scene() });
  assert.deepEqual(r.errors, []);
  const [s] = r.stairs;
  assert.equal(s.riser_count, 17);
  assert.ok(s.headroom.minimum < 2.0 && s.headroom.obstructions.length > 0);
  assert.ok(s.diagnostics.some((d) => d.code === "headroom-target"));
  assert.ok(s.opening_needed && s.opening_needed.length >= 1);
  assert.ok(s.opening_uncovered > 0);
});

test("with the stair room cut from the floor above, the headroom is met and the opening covered", () => {
  const [s] = analyse({ nodes: scene({ hole: true }) }).stairs;
  assert.ok(s.headroom.obstructions.length === 0, JSON.stringify(s.headroom));
  assert.ok(s.opening_uncovered < 1e-6);
  assert.ok(!s.diagnostics.some((d) => d.code === "going-target" || d.code === "riser-target"));
});

test("a short flight fails Pascal's going and comfort targets", () => {
  const [s] = analyse({ nodes: scene({ hole: true, length: 3.6 }) }).stairs;
  const codes = s.diagnostics.map((d) => d.code);
  assert.ok(codes.includes("going-target") && codes.includes("comfort-target"), codes.join(","));
});

test("rooms over rooms, clear heights and heads under beams", () => {
  const r = analyse({ nodes: scene() });
  const over = r.stacks.find((x) => x.upper === "zone_bath");
  assert.equal(over.lower, "zone_kitchen");
  assert.ok(Math.abs(over.overlap - 9) < 1e-6);
  const kitchen = r.clear_heights.find((x) => x.zone === "zone_kitchen");
  assert.ok(Math.abs(kitchen.clear - 2.8) < 1e-9 && Math.abs(kitchen.volume - 44.8) < 1e-6);
  const [h] = r.heads_under_beams;
  assert.equal(h.opening, "window_a");
  assert.ok(Math.abs(h.head - 2.4) < 1e-9 && Math.abs(h.soffit - 2.6) < 1e-9);
});

// Stage D9 (OD-92): a plan out to IFC by Pascal's exporter and back by its converter, and the rooms its
// editor finds from the walls.
function boxRoom() {
  const walls = [[[0, 0], [4, 0]], [[4, 0], [4, -3]], [[4, -3], [0, -3]], [[0, -3], [0, 0]]];
  return [
    { id: "site_b", type: "site", parentId: null, children: ["building_b"] },
    { id: "building_b", type: "building", parentId: "site_b", children: ["level_b"] },
    { id: "level_b", type: "level", parentId: "building_b", level: 0, height: 3.0,
      children: ["slab_b", ...walls.map((_, i) => `wall_b${i}`)] },
    { id: "slab_b", type: "slab", parentId: "level_b", polygon: [[0, 0], [4, 0], [4, -3], [0, -3]], elevation: 0, thickness: 0.2 },
    ...walls.map(([start, end], i) => ({ id: `wall_b${i}`, type: "wall", parentId: "level_b", start, end, thickness: 0.2, height: 3.0,
      children: i === 0 ? ["door_b"] : [] })),
    { id: "door_b", type: "door", parentId: "wall_b0", wallId: "wall_b0", position: [2, 1.05, 0], width: 0.9, height: 2.1 },
  ];
}

test("Pascal's editor finds the room the four walls close, drawn to their centrelines", () => {
  const { rooms } = detectRooms({ nodes: boxRoom() });
  assert.equal(rooms.level_b.length, 1);
  const xs = rooms.level_b[0].map((p) => p.x).sort((a, b) => a - b);
  assert.deepEqual([xs[0], xs.at(-1)], [0, 4]);
});

test("a scene goes out as IFC and comes back with its walls, door and storey", async () => {
  const { ifc, errors } = ifcExport({ nodes: boxRoom(), name: "box", timestamp: "2026-12-17T00:00:00Z" });
  assert.deepEqual(errors, []);
  assert.match(ifc, /^ISO-10303-21;/);
  assert.match(ifc, /FILE_SCHEMA\(\('IFC4/);
  assert.equal(ifcExport({ nodes: boxRoom(), name: "box", timestamp: "2026-12-17T00:00:00Z" }).ifc, ifc);
  const { scene } = await ifcImport({ data_b64: Buffer.from(ifc).toString("base64") });
  const kinds = Object.values(scene.nodes).map((n) => n.type);
  assert.equal(kinds.filter((k) => k === "wall").length, 4);
  assert.equal(kinds.filter((k) => k === "door").length, 1);
  assert.ok(kinds.includes("level"));
});
