# Block 5: OpenCAD Adapters

**Status: built for plates and sheet-metal brackets (2026-11-26); sandbox hardened (2026-11-27).** Package `edp_b5_opencad`.

Runs the generated script, checks the solid, verifies it against the drawing and exports it (plan Phase 4 OpenCAD tasks 1 to 3). Output: `step` artifact; STL is also written to the Fabric.

| Built | Detail |
|---|---|
| Static check | Before anything runs, `policy.py` reads the script's syntax tree and refuses it (`SCRIPT_REFUSED`, severity block) when it imports anything but `cadquery` and `math`, names an escape (`open`, `exec`, `eval`, `getattr`, `os`, `sys`, `subprocess`, `socket` and the like, or any `__name`), or reads an attribute that starts with `_`, starts with `export`/`import` (CadQuery file I/O), or is a frame internal, `format`, or a CadQuery submodule such as `cqgi` or `exporters`. Every template script passes. The lists are block settings drawn from the two templates, not plan values; a static check of Python is one layer, not a sandbox |
| Sandbox | `runner.py` runs the script in its own Python process, `python -I -S` with only the interpreter's site-packages on its path (no `.pth` file is read, so the workspace's platform packages are not importable), a minimal environment (interpreter `PATH`, `SYSTEMROOT` and a few system variables; `TEMP`, `TMP` and home point at the run's folder; no API key or `EDP_*` setting), and a time limit (`EDP_SANDBOX_TIMEOUT_S`, OD-58) on the whole process tree: a Windows Job Object with kill-on-close (`taskkill /T /F` if one cannot be made) or a POSIX process group, ended after every run, so nothing the script started outlives it. Output goes to a log file, never a pipe. It is not a container without network (OD-21): past the static check, a script can still read and write files and open connections as the server's user |
| Independent check | The runner's own report is trusted only for the script's error message. Block 5 copies the STEP out of the script's folder and `checker.py`, a second process that never runs generated code (started alongside the runner so the CadQuery imports overlap), reads it and measures validity, volume, bounding box and probes, and writes the STL from it. A script cannot forge these figures |
| Validity | `BRepCheck_Analyzer`, exactly one solid, volume > 0. Failure gives `INVALID_SOLID` |
| Dimensional check, plate | Bounding box against length, width and thickness. Three probes per hole: the bore centre is empty, a point just inside the drawn diameter is empty, and the material just outside is solid |
| Dimensional check, bracket | Bounding box against flange B, width and flange A. Sheet thickness: a probe pair either side of the top face of flange B (at a spot clear of every bore) and of the inner face of flange A. Bend: four probes on the 45-degree line through the bend centre, either side of the inner and of the outer radius (a sharp corner fails them). Three probes per hole, as for the plate |
| Flags | Failure gives `DIMENSION_MISMATCH` with the locator of the drawing dimension the check tests (thickness, bend radius or hole diameter) |
| Export | STEP (runner) and STL (check process, from the STEP) through the CadQuery exporters |

The template is told apart by its parameter names (`template_of`): `flange_a`, `flange_b`, `width`, `thickness`, `bend_radius` for a bracket; `length`, `width`, `thickness` for a plate. Probe offset: 0.25 mm, capped at a quarter of the sheet thickness for bracket faces (a block setting, not a plan value; OD-68).

Not built:
- file and network isolation for generated code (needs an OS sandbox: container or AppContainer; OD-21, OD-67);
- watertightness and minimum-thickness checks;
- glTF/GLB export and thumbnails;
- the FreeCAD fallback;
- the CadAdapter protocol of deck slide 47.

Planned stack (plan §4.2): OCP (OpenCascade), BRepCheck_Analyzer, trimesh, CadQuery exporters, FreeCAD headless fallback.
