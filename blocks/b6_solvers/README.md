# Block 6: Solver Connectors

**Status: CalculiX connector built for the construction slice (2026-11-26); mesh convergence study and mesh quality check added (2026-11-27); Code_Aster and FEniCSx connectors, solver selection and the FMEA input added (2026-11-30).** Package `edp_b6_solvers`.

Meshing, solver runs and margins per load case. Outputs: `margins`, and `solver_runs`, the Run Store record (schema in `edp_contracts.artifacts.solver_runs`).

## How a run works

1. The material card and load cases come from the run's domain pack (`domain_packs/<pack>/`, [ADR-0010](../../docs/adr/0010-domain-packs-and-pass-through.md)); the yield strength is chosen by plate thickness. The part family comes from the design graph (a bend means a bracket; a complete plate outline means the pack's plate family, `base_plate` in construction). When no load case in the pack applies to that family, the run passes through with an info `SKIPPED` flag (ADR-0010, OD-68), so a bracket never reaches the base-plate uplift case.
2. Gmsh meshes the STEP model into C3D10 tetrahedra in its own process (`gmsh_mesh.py`) with the high-order optimiser on (`Mesh.HighOrderOptimize = 1`), and the mesh is checked (`mesh_check.py`, see "Mesh quality check"): while any element is inverted (minimum scaled Jacobian at or below zero) it is re-meshed at 0.95, then 0.9 times the sizes. `gmsh_mesh.py` finds the bore and top-face node sets on the solid as imported and maps them through a z-stretch by their centre of mass (block 7 stretches plates along z), so the sets survive the stretch.
3. Boundary conditions come from the load case. For `base_plate_uplift`, the anchor bores are fixed, and the column's tension is applied as equal nodal forces over the footprint on the top face.
4. CalculiX runs in its own process. Von Mises stress is read at the integration points, displacement at the nodes.
5. Margin = (f_y / gamma_M0) / peak von Mises stress. Each margin links to the solver run, the load-case row (pack file hash and case id) and the model version (AC-P5-04).

## Benchmark gate

`test_cantilever_benchmark_within_three_percent` models a 200 × 20 × 20 mm cantilever under a 1 kN tip load and compares it with Timoshenko beam theory. It agrees within 3 % (plan Phase 5 exit criterion; AC-P5-01). One case is not a benchmark suite; NAFEMS-style cases are still to be added.

## Mesh convergence study (OD-57)

Plan §7 tracks mesh convergence for solvers with no target (acceptance-criteria.md §6); plan Phase 5 lists "meshes with quality checks (optional convergence study)". `edp_b6_solvers.convergence` runs block 6's own pipeline (same mesher, size rule, boundary conditions, material card and load case) at several scalings of the size rule and reports, per level: elements, nodes, representative size h = (V/N)^(1/3), minimum scaled Jacobian, peak von Mises stress and where it is, peak displacement, two stress measures away from the fixed bores, and meshing and solve seconds. Between levels: relative changes; with three or more levels, the convergence type, observed order, Richardson extrapolation and GCI of the three finest levels (Roache's GCI in the form of Celik et al. 2008).

| Setting | Value | Status |
|---|---|---|
| Refinement factors on block 6's max and min size | 1.41, 1.0, 0.71 by default (the suite also ran 0.5) | Starting values, not plan values (OD-57). Factor 1.0 is block 6's mesh |
| Exclusion distance for `away_peak` | 1 and 2 plate thicknesses from the nearest fixed bore surface | Starting values (OD-57). Reason: Saint-Venant decay over about one section depth |
| `footprint_mean` | volume-weighted mean von Mises of elements inside the column footprint | Global check, not a design stress |
| GCI safety factor | 1.25 (three or more grids) | Published method (Celik et al. 2008), not plan |
| Minimum refinement ratio warning | 1.3 | Published method (Celik et al. 2008), not plan |
| Noise share for the convergence type | 1 % | Starting value (OD-57) |

**The fixed-bore peak.** Block 6 fixes every node on the anchor bores (OD-56). In linear elasticity the stress where a fixed surface meets a free one is singular: it grows as the elements there shrink and has no converged value. The study reports it instead of smoothing it: `FIXED_BORE_SINGULARITY` (`singular` when the peak is at a fixed bore at every level, rises at every refinement and three levels diverge; `suspected` when it is at a fixed bore at every level and rises at every refinement or does not converge). It also flags `MESH_QUALITY` when a level has a minimum scaled Jacobian at or below zero. The bores are found from the mesh (a circle fitted to each cluster of fixed nodes), so the study works on any STEP.

Run it through blocks 1, 2, 4 and 5 on construction drawings (block 3 does not change what block 6 reads):

```bash
uv run python -m edp_eval.suites.mesh_convergence --golden eval/golden/data/construction \
    --ids 006 003 000 --variant 003:30 --factors 1.41 1 0.71 0.5 --budget-s 200 --out var/mesh-convergence.json
```

`--budget-s` skips finer levels once a drawing's study has run that long (the machine is shared). A level that cannot be meshed or solved (memory, time) is listed in `failed_levels` with the solver's error lines and flagged `LEVEL_FAILED` (information); finer levels are then skipped and the coarser levels are still reported. Or on one STEP and its design graph: `uv run python -m edp_b6_solvers.convergence --step M.step --graph G.json`.

### Results (2026-11-26, illustrative 100 kN uplift, OD-56)

Measured on the earlier build, before the high-order optimiser was added (2026-11-27, "Mesh quality check"): the study's levels then meshed without it. The current code meshes every level with block 6's optimiser setting, so factor 1.0 is block 6's current first mesh; the study was not re-run on it. On 006 the optimiser changes the mesh (block 6's own mesh: minimum scaled Jacobian 0.303 instead of −0.03, peak unchanged at 33.94 MPa), so a re-run will not reproduce the 006 mesh-quality figures below; on 003 block 6's mesh and peak were unchanged by the optimiser.

Peak von Mises stress (MPa) and the margin it gives, by factor of block 6's size rule; factor 1.0 is what block 6 reports.

| Drawing | 1.41 | 1.0 | 0.71 | 0.5 | Peak at a fixed bore | Verdict |
|---|---|---|---|---|---|---|
| 003, 580 × 290 × 15, S355JR | 848.5 (0.42) | **986.3 (0.36)** | 1042.8 (0.34) | CalculiX crashed (see below) | every level | suspected: +16.2 %, +5.7 % |
| 003 at 30 mm (re-run) | 253.2 (1.36) | **258.4 (1.34)** | 255.6 (1.35) | 297.7 (1.16) | every level | suspected: +2.1 %, −1.1 %, +16.5 % |
| 006, 260 × 250 × 25, S275JR | 29.4 | 33.9 | 33.6 | 41.0 | every level | suspected: +15.3 %, −0.9 %, +21.8 % |
| 000, 490 × 390 × 40, S275JR | 76.3 | 76.8 | 87.8 | 89.8 | every level | suspected: +0.6 %, +14.3 %, +2.3 % |

What converges and what does not:

- **Peak displacement** converges: from factor 1.0 to the finest level it changes by at most 1.2 % on 003, 003 at 30 mm and 000 (2.605 to 2.608 mm on 003, GCI 0.0 %; 0.354 to 0.357 mm at 30 mm, GCI 1.9 %). On 003 and 000 both changes are below 1 %, so the study warns that the convergence type is within numerical noise.
- **The peak stress at the fixed bore does not settle.** On every drawing it sits in an element touching a fixed bore at every level, and on the finest step it still moves by 2 to 22 %. On 003 three levels happen to look convergent (observed order 2.2, extrapolated 1102 MPa, GCI 7.1 %), but the theory says the value has no limit; the extrapolation is not a converged stress. On 003 at 30 mm the margin drops from 1.34 to 1.16 at factor 0.5.
- **`away_peak` at one thickness** changes 1.5 % from factor 1.0 to 0.71 on 003 (465 to 472 MPa), but it sits on the edge of the excluded zone at every level: it reads the bore's decaying field at distance d, so its value depends on the chosen d. On 000 the away peak is far from the bores (about 150 mm, under the load) and converges slowly (observed order 1.0, GCI 8.4 %).
- **Mesh quality:** in this study block 6's own mesh of 006 (factor 1.0) had a minimum scaled Jacobian of −0.03, and the 1.41 mesh of 000 −0.05: an inverted curved element. At the time block 6 recorded the value but did not check it; it now does (see "Mesh quality check"). The study's levels now mesh with block 6's high-order optimiser too; these figures are from the build before it.
- On 006 all four bores lie inside the HEA 200 footprint, so the load goes almost straight into the fixed bores (stresses about 30 MPa); its away-from-bore numbers mostly measure the loading model (OD-56), not the plate.

Run time on this 14-core machine, shared with other runs: 006 88 s, 003 257 s (factor 0.5 skipped by the budget), 000 258 s, 003 at 30 mm 214 s; 816 s for the suite. A second run on that build gave the same meshes and the same numbers (element counts, stresses, displacements) and took 790 s. CalculiX solve time grows about fourfold per level (003: 9, 41, 160 s).

**003 at factor 0.5 does not run on this machine.** Run alone, Gmsh meshes it, then CalculiX stops with an access violation (Windows exit code 0xC0000005) right after "Static analysis was selected", about 476 s into the level; an earlier run with three levels stopped the same way. From the 0.71 level (87,968 elements, 147,912 nodes) and the growth seen on the other drawings, the 0.5 mesh is roughly 2.5 times larger: about 370,000 nodes, 1.1 million degrees of freedom (an estimate; the failed level records no mesh size). The cause (memory, or a limit of the conda-forge CalculiX build's direct solver) is not established. The study now records such a level under `failed_levels` and keeps the coarser ones.

What a defensible reporting rule could be is open (OD-57): the study shows the margin from a fixed-bore peak is a property of the mesh. A candidate, for the structural engineer to decide: keep reporting block 6's factor-1.0 margin, but label it mesh-dependent whenever the peak touches a fixed bore, and report beside it the converged quantities (displacement, and a stress at least two thicknesses from the bores where it is not on the zone edge); the lasting fix is a bolt and washer model that removes the clamped edge (OD-56).

## Mesh quality check (2026-11-27)

Plan Phase 5 asks for "meshes with quality checks" and gives no rule. `edp_b6_solvers.mesh_check` is the one copy of the check, used by block 6 and by block 7 (which meshes through block 6's connector):

| Step | What happens | Status |
|---|---|---|
| Optimise | Gmsh `Mesh.HighOrderOptimize = 1` on every mesh: moves only the nodes of elements below Gmsh's quality threshold, so a mesh without poor elements comes out unchanged | Starting value, not a plan value (OD-57) |
| Re-mesh | While the minimum scaled Jacobian is at or below zero, re-mesh with the sizes times the next factor of `REMESH_FACTORS` = 1.0, 0.95, 0.9 | Starting values (OD-57, OD-65) |
| Flag | `MESH_QUALITY`: `info` when a re-mesh gave a valid mesh; `review` when none did, and the run then solves on the mesh with block 6's own sizes and says the results may be wrong | |
| Record | `metrics["mesh_check"]` (every attempt), the `SolverRun` assumptions and the `MeshInfo` sizes | |

Measured 2026-11-27: on 006 the optimiser removed the three inverted elements (minimum scaled Jacobian −0.0275 to 0.303) and the peak stayed 33.94 MPa; on 003 the mesh and the peak (986.25 MPa, margin 0.36) were unchanged, and the 30 mm re-run still gives 1.335. Gmsh's other optimiser mode (2) also removed the inversions but moved the peaks by 0.1 to 0.35 %, so mode 1 was kept.

When CalculiX fails, `run_ccx` raises `solver_failure`: the exit code (in hex) and the lines that name an error, instead of the last 800 characters of the model summary.

## Connectors (OD-3, decided 2026-11-24: "all solver")

| Folder | Solver | Role | Source | Note |
|---|---|---|---|---|
| `src/edp_b6_solvers/calculix.py` | CalculiX | Default structural solver | plan Phase 5 task 3 | **Built.** GPL: separate process (plan §9); setup guide §3a |
| `src/edp_b6_solvers/code_aster.py` | Code_Aster | Cases CalculiX cannot cover | plan Phase 5 task 3 | **Built** (2026-11-30, OD-74): linear static only. GPL: separate process (plan §9); setup guide §3a |
| `src/edp_b6_solvers/fenicsx.py`, `fenicsx_solve.py` | FEniCSx | Custom physics | plan Phase 5 task 3 | **Built and wired** (2026-11-30, OD-75): linear static only; block 6 selects it with `params["solver"] = "fenicsx"`. LGPL: separate process; its environment holds a proprietary Intel MPI runtime (licence decision open, OD-75); setup guide §3a |
| `ansys_import/` | Ansys result import | Import results from Ansys runs | deck slides 27, 65, 90 | Not started. Needs an Ansys licence (deck slide 90); added by OD-3 |

Not built:
- contact, bolt preload, nonlinear material;
- fatigue and buckling;
- DoE batches inside block 6 (block 7 runs its DoE points through block 6's mesher, mesh check and connector code).

Planned stack (plan §4.2): Gmsh / Netgen, CalculiX, Code_Aster, FEniCSx, meshio, PyVista. The deck also names FreeCAD FEM for CalculiX runs (deck slides 20, 65; plan-vs-deck L4).

## Code_Aster connector (2026-11-30, OD-74)

`src/edp_b6_solvers/code_aster.py` solves the problem `calculix.write_inp` writes, on the same block 6 mesh, with Code_Aster 18.1.17 (conda-forge `code-aster`, sequential `nompi` build). OD-3 ("all solver") and plan Phase 5 task 3 name Code_Aster. The build is GPL-3.0-only AND CECILL-C AND Apache-2.0 AND LGPL-3.0-only, so it runs only as a separate process, through its own entry point `run_aster` and an `.export` job file; nothing in the workspace imports `code_aster`. It is found through `EDP_CODE_ASTER` (the conda environment folder), else `tools/conda-aster` (setup guide §3a). Without it, `run_code_aster` raises `SolverUnavailableError` and the Code_Aster benchmark is skipped; the unit tests use a fake runner and always run.

Call style, like `run_ccx(write_inp(mesh, E, nu, fixed, loads), mesh, timeout)`:

```python
code_aster.run_code_aster(code_aster.write_study(mesh, E, nu, fixed, loads), mesh, timeout)  # -> calculix.Results
```

| Item | What the connector does | Status |
|---|---|---|
| Mesh | Code_Aster's text mesh format (`LIRE_MAILLAGE(FORMAT="ASTER")`), cells `TETRA10`. Code_Aster orients a tetrahedron the other way round from CalculiX, so corners 2 and 3 swap and the mid-edge nodes follow their edges: `TETRA10_ORDER = [0, 2, 1, 3, 6, 5, 4, 7, 9, 8]` | Tested without Code_Aster (`test_tetra10_is_reordered_with_each_mid_node_on_its_edge`) and by the benchmark |
| Model | `MODELISATION="3D"`, isotropic linear elastic (`DEFI_MATERIAU/ELAS`, E and nu from the material card) | Same model as CalculiX |
| Supports, loads | Fixed nodes: `DDL_IMPO` DX = DY = DZ = 0. Loads: `FORCE_NODALE`, one node group per distinct force vector (block 6 loads are equal forces, so one group) | Same as `*BOUNDARY` and `*CLOAD` |
| Analysis, linear solver | `MECA_STATIQUE`, MUMPS direct solver | Starting value (OD-74) |
| Stress | `CALC_CHAMP` `SIGM_ELGA` and `SIEQ_ELGA`; von Mises (`VMIS`) at Code_Aster's integration points of `TETRA10`, which are 5 per element (measured), not CalculiX's 4; the peak is the largest of them. `max_point` is the peak element's corner centroid, as `run_ccx` | Element default kept (OD-74); no projection or smoothing |
| Reading results | The study writes the `DEPL` and `SIEQ_ELGA` tables (`CREA_TABLE`) as JSON to a path the connector passes in `EDP_ASTER_OUT`. Code_Aster 18 names nodes and cells by their 1-based position in the mesh file, not by the names written there; the connector maps positions back to block 6's ids | Measured 2026-11-30 on a one-element mesh |
| Job limits | Process timeout = block 6's `timeout_s()`; Code_Aster's own `time_limit` 60 s above it so the process timeout governs; `memory_limit` 4096 MB; 1 CPU | Starting values (OD-74) |

### Solver selection (`params["solver"]`)

Block 6 picks the connector from `SOLVERS` in `block.py` by `params["solver"]`: `calculix` (default, plan Phase 5 task 3), `code_aster`, `fenicsx`. Each entry names the connector module, its writer `(mesh, E, nu, fixed, loads) -> job` and its runner `(job, mesh, timeout) -> calculix.Results`, and the run-id prefix (`ccx`, `aster`, `fx`); a connector is imported only when selected. The solver name and the version the solver reports go to `SolverRun.solver` and `solver_version`, and the name to `metrics["solver"]`. An unknown name fails the run with an `UNKNOWN_SOLVER` block flag before meshing; a selected solver that is not installed fails it with `SOLVER_UNAVAILABLE`. Block 7 and the convergence study still call CalculiX directly.

### Benchmark and comparison (measured 2026-11-30)

| Case | CalculiX | Code_Aster | Difference |
|---|---|---|---|
| Cantilever 200 × 20 × 20 mm, 1 kN, Gmsh 4 / 2 mm (6,481 elements, 11,222 nodes), tip deflection; Timoshenko 0.95981 mm | 0.955375 mm (−0.46 %) | 0.955375 mm (−0.46 %) | 2e-6 % |
| Same, peak von Mises (at the clamped end) | 157.06 MPa | 151.93 MPa | −3.3 % |
| Demo plate 003 (580 × 290 × 15, S355JR, illustrative 100 kN, OD-56), block 6's mesh (34,893 elements, 62,584 nodes), peak displacement | 2.60543 mm | 2.60545 mm | +0.0009 % |
| Same, peak von Mises (same element, at a fixed bore) | 986.25 MPa, margin 0.36 | 941.00 MPa, margin 0.38 | −4.6 % |

AC-P5-01 is met for the Code_Aster connector on the one cantilever case (`test_code_aster_cantilever_benchmark_within_three_percent`, which also checks that the largest deflection maps back to a free-end node and the peak stress to the clamped end); a NAFEMS-style set is still missing (TBD-AC-5). Displacements agree to round-off: the same mesh, element shape functions, supports and loads give the same discrete solution. The peak stresses differ because the two codes sample the stress at different integration points of the same element (5 against 4), and on plate 003 that element touches a fixed bore, where the stress is singular and grows steeply over the element (OD-57). The −4.6 % is therefore a sampling difference at a singularity, not a disagreement between the solvers; it shows again that the fixed-bore peak, and the margin from it, depend on how the stress is read as well as on the mesh.

Wall time on this shared 14-core machine, per solve: cantilever CalculiX 3.7 s, Code_Aster 20.0 s; plate 003 CalculiX 27.0 to 29.6 s, Code_Aster 30.0 to 30.1 s (whole block 6 run with meshing: 31.5 to 33.0 s and 34.3 s). About 15 s of every Code_Aster run is start-up (`run_aster`, Python and the element catalogue).

Not done: only linear static; no parallel (MPI) build; no MED mesh output; the cases Code_Aster is in the plan for (those CalculiX cannot cover) are not yet defined.

## FEniCSx connector (2026-11-30, OD-75)

`src/edp_b6_solvers/fenicsx.py` solves the problem `calculix.write_inp` writes, on the same block 6 mesh, with DOLFINx 0.11 (conda-forge `fenics-dolfinx`). OD-3 ("all solver") and plan §4.2 block 6 name FEniCSx. DOLFINx, FFCx and UFL are LGPL-3.0-or-later, so they run only in their own process: `fenicsx_solve.py` (imports only dolfinx, basix, ufl, mpi4py, numpy, scipy, cffi and the standard library, like `gmsh_mesh.py`) in the environment `EDP_FENICSX_PYTHON` names, else `tools/conda-fenicsx` (setup guide §3a). Without it, `run_fenicsx` raises `SolverUnavailableError` and the FEniCSx tests are skipped.

Call style, like `run_ccx(write_inp(mesh, E, nu, fixed, loads), mesh, timeout)`:

```python
fenicsx.run_fenicsx(fenicsx.write_job(mesh, E, nu, fixed, loads), mesh, timeout)  # -> calculix.Results
```

| Item | What the connector does | Status |
|---|---|---|
| Mesh | The C3D10 mesh as a P2 geometry. Mid-edge nodes are reordered from CalculiX order (edges 1-2, 2-3, 3-1, 1-4, 2-4, 3-4) to Basix order (edges 2-3, 1-3, 1-2, 0-3, 0-2, 0-1): `CCX_TO_DOLFINX = [0, 1, 2, 3, 9, 8, 5, 7, 6, 4]`. The solver process checks that every displacement node lands on its mesh node | Tested without FEniCSx (`test_c3d10_nodes_map_to_dolfinx_p2_order`) and against the installed Basix |
| Space | Vector P2 Lagrange: the same nodes as the C3D10 mesh | |
| Material, supports, loads | Isotropic linear elasticity (E, nu from the material card); fixed nodes clamped in x, y, z; loads added as nodal forces to the right-hand side, as CalculiX's `*CLOAD` | Same model as CalculiX |
| Stiffness quadrature | Degree 2 (4 points), the rule CalculiX uses for C3D10 | Starting value (OD-75) |
| Stress | Von Mises at the same 4 points in every element; the peak is the largest of them, as block 6 reads CalculiX's integration-point stresses. `max_point` is the peak element's corner centroid (as `run_ccx`); the integration point itself is in `extra["max_quadrature_point"]`. No projection or smoothing | Starting value (OD-75) |
| Linear solver | SciPy direct sparse LU (SuperLU); Jacobi-preconditioned CG to 1e-10 only if the LU runs out of memory. The conda-forge win-64 DOLFINx 0.11 has no PETSc | Starting value (OD-75) |
| Windows specifics | FFCx compiles each form at run time; with no Visual C++ the solver process uses the environment's MinGW-w64 GCC (`-std=c17`, and `__STDC_NO_COMPLEX__` so the kernel structs match the Visual C++ build of DOLFINx). Intel MPI runs one process with `FI_PROVIDER=tcp` | |

### Benchmark and comparison (measured 2026-11-30)

| Case | CalculiX | FEniCSx | Difference |
|---|---|---|---|
| Cantilever 200 × 20 × 20 mm, 1 kN, Gmsh 4 / 2 mm (6,481 elements, 33,666 dof), tip deflection; Timoshenko 0.95981 mm | 0.955375 mm (−0.46 %) | 0.955375 mm (−0.46 %) | 2e-6 % |
| Same, peak von Mises | 157.06 MPa, element 9018 | 157.06 MPa, element 9018 | < 1e-5 % |
| Demo plate 003 (580 × 290 × 15, S355JR, illustrative 100 kN, OD-56), block 6's mesh (34,893 elements, 62,584 nodes, 187,752 dof), peak von Mises | 986.25 MPa, margin 0.36, element 50472 | 986.25 MPa, margin 0.36, element 50472 | −9e-6 % |
| Same, peak displacement | 2.6054 mm, node 33779 | 2.6054 mm, node 33779 | 1e-6 % |

AC-P5-01 is met for the FEniCSx connector on the one cantilever case (`test_fenicsx_cantilever_benchmark_within_three_percent`), the same single case as CalculiX; a NAFEMS-style set is still missing (TBD-AC-5). The two connectors agree to round-off because they solve the same discrete problem (same mesh, element, 4-point rule, supports and nodal loads); the agreement checks the connector, not the model. In particular it says nothing new about the fixed-bore peak on plate 003, which stays mesh-dependent (OD-57): a second solver on the same mesh reproduces the same singular value.

Wall time on this shared 14-core machine, per solve: cantilever CalculiX 2.6 s, FEniCSx 10.5 s (2.3 s imports, about 3 s compiling forms, 2.1 s LU); plate 003 CalculiX 23.1 s, FEniCSx 48.9 s (37.3 s SuperLU). The forms are compiled into the run's temporary folder, so every run compiles again.

Block 6 selects FEniCSx with `params["solver"] = "fenicsx"` (see "Solver selection").

Not done: no parallel (MPI) runs; no physics beyond linear elasticity; the licence decision on the environment's Intel MPI runtime (`impi_rt`, Intel Simplified Software License, proprietary) and GCC (GPL-3.0 with the runtime exception) (OD-75).

## FMEA input (2026-11-30, OD-76)

Plan §2.1 lists FMEA sheets among the input types (I4); acceptance-criteria.md §6 has block 6 take "FMEA sheets parsed for failure modes". Neither plan nor deck gives a format or a mapping, so everything here is a starting value (OD-76). `src/edp_b6_solvers/fmea.py` reads the pack's `fmea.csv` (`domain_packs/<pack>/fmea.csv`); a pack without one runs as before.

| Item | What block 6 does |
|---|---|
| Format | CSV only (openpyxl is not a dependency; an XLSX file is refused with a message). Columns item, failure_mode, effect, cause, severity, occurrence, detection, rpn, recommended_action, load_case_id, quantity, plus id and illustrative |
| Ratings | Severity, occurrence and detection positive integers when given, may be empty; RPN must equal S × O × D, or is computed when empty; the scale is not checked |
| Locators | Each row: the file's SHA-256 as `file_id`, `row N` as handle (the header is row 1) |
| Mapping | A mode is checked when block 6 produced a margin for its `load_case_id` and `quantity` |
| Flags | `FMEA_MODE_NOT_CHECKED` (info, on the row) when no margin covers the mode; `FMEA_LOAD_CASE_UNKNOWN` (review) when the load case is not in the pack; `ILLUSTRATIVE_FMEA` (info) for an illustrative sheet; `FMEA_INVALID` (block) when the sheet does not parse |
| Record | `metrics["fmea"]`: per mode its id, row, failure mode, load case, quantity, status (`checked`, `not_checked`, `unknown_load_case`), the margins and whether it is illustrative |

The construction sheet holds two illustrative modes under the uplift case: BP-FM-01, plate yields (stress, checked by block 6's margin), and BP-FM-02, excessive deflection (displacement, not checked: the pack has no displacement limit). Severity, occurrence, detection and RPN are empty. Open (OD-76): owner and signer of the sheet, the rating scale, XLSX, one mode mapped to several checks, and whether block 8 lists FMEA coverage in the report.
