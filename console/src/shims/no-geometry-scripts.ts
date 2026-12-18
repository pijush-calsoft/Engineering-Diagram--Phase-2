// Stand-in for @pascal-app/geometry-script in Pascal Editor's vendored source (stage D9, OD-92). Geometry
// scripts are Pascal's AI-authored objects, compiled in a sandbox; the console makes no model calls and does
// not ship them. The import fails with this message, which Pascal's editor reports.
throw new Error("Geometry scripts are not available in the console");
export {};
