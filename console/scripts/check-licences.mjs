// Licence gate for npm packages (plan §9), the counterpart of edp_ci.license_gate.
// Reads the licence that package-lock.json records for every installed package.
import { readFileSync } from "node:fs";

// Plan §9: permissive licences allowed anywhere.
const ALLOWED = new Set(["MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "MPL-2.0"]);
// Not named in plan §9; allowed pending sign-off (OD-31).
// Unlicense (a public-domain dedication): robust-predicates, under polygon-clipping, under Pascal's core
// (stage D8, OD-91).
const PENDING = new Set(["ISC", "0BSD", "OFL-1.1", "Unlicense"]);
// Packages whose package.json names no licence, read from their LICENSE file instead.
const CHECKED = new Map([
  // MIT per its LICENSE file (2019, Tim van Scherpenzeel); under drei's detect-gpu (stage D8).
  ["node_modules/webgl-constants", "MIT"],
]);

// The console's lock file, or the one named on the command line (the Pascal adapter, stage D8).
const lockPath = process.argv[2] ?? new URL("../package-lock.json", import.meta.url);
const lock = JSON.parse(readFileSync(lockPath, "utf8"));
const failures = [];
const pending = new Map();
for (const [path, meta] of Object.entries(lock.packages)) {
  if (!path) continue;
  const licence = meta.license ?? CHECKED.get(path) ?? "(none)";
  const ids = licence.replace(/[()]/g, "").split(/\s+OR\s+/);
  if (ids.some((id) => ALLOWED.has(id))) continue;
  if (ids.some((id) => PENDING.has(id))) {
    pending.set(licence, (pending.get(licence) ?? 0) + 1);
    continue;
  }
  failures.push(`${path}: ${licence}`);
}
const total = Object.keys(lock.packages).length - 1;
for (const [licence, n] of pending) console.log(`pending sign-off (OD-31): ${licence} x${n}`);
if (failures.length) {
  console.error(`Licence gate FAILED for ${failures.length} of ${total} packages:\n  ${failures.join("\n  ")}`);
  process.exit(1);
}
console.log(`npm licence gate passed: ${total} packages.`);
