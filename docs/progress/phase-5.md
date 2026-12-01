# Phase 5 log: Solver Connectors (block 6) and Surrogate (block 7)

| | |
|---|---|
| Plan reference | plan §6 Phase 5 (6 weeks, R1); deck slides 48, 50, 53 |
| Status | In progress. CalculiX connector with Gmsh meshing and a mesh quality check, domain-pack material cards and load cases, margins and the Run Store record built; mesh convergence study run (OD-57); block 7 surrogate, DoE and failure envelope built for one design variable (thickness) on prismatic plates; Code_Aster (OD-74) and FEniCSx (OD-75) connectors built 2026-11-30 and chosen per run with `params["solver"]`; the pack's FMEA sheet read by block 6 (OD-76); Ansys result import not started |
| Last updated | 2026-11-30 |

## 1. What was built

| Item | Where |
|---|---|
| `edp-b6-solvers` block: STEP + design graph to `margins` and `solver_runs` | `blocks/b6_solvers/` |
| Gmsh mesher in its own process, C3D10 in CalculiX node order, mesh quality (minimum and mean scaled Jacobian) | `edp_b6_solvers.gmsh_mesh` |
| CalculiX deck writer, runner and `.dat` reader (von Mises at integration points, displacement at nodes) | `edp_b6_solvers.calculix` |
| Domain-pack loader: files identified by SHA-256; material card by grade and thickness | `edp_b6_solvers.packs`, `domain_packs/construction/` |
| `solver_runs` artifact schema v0.1 (additive; the contract stays v0.1) | `contracts/src/edp_contracts/artifacts/solver_runs.py` |
| Tool setup without containers: CalculiX from conda-forge through micromamba, Gmsh wheel in its own venv, both outside the licence-gated workspace | [setup guide §3a](../setup/local-environment.md) |

## 2. Exit criteria (acceptance-criteria.md §6)

| ID | Status |
|---|---|
| AC-P5-01 benchmark within 3 % of reference | **One case met, for each of the three connectors**: a cantilever tip deflection against Timoshenko beam theory (`test_cantilever_benchmark_within_three_percent`; since 2026-11-30 also `test_code_aster_cantilever_benchmark_within_three_percent` and `test_fenicsx_cantilever_benchmark_within_three_percent`, all −0.46 %, §9). A NAFEMS-style set and hand-calculated plate cases are still needed (TBD-AC-5) |
| AC-P5-04 every margin links to solver run, load-case row and model version | **Met**: required fields, filled from the run id, the pack file hash with case id, and the STEP URI with its hash |
| AC-P5-02 surrogate hold-out error ≤ 5 % | **Built; met on plate 003, not on 006.** Current code (after the block 6 mesh check, `per_thickness`): 3.7 % at 15 mm and 4.1 % at 30 mm on 003, 8.5 % on 006 (`SURROGATE_ERROR_ABOVE_TARGET`, review). First build: 6.3 % at 15 mm (above), 1.0 % at 30 mm. Error definition: maximum relative error of the peak stress on the hold-out points (TBD-AC-5). See §6 |
| AC-P5-03 calibrated 90 % intervals | **Built, calibration not shown.** Coverage observed on 6 points per run (6 of 6 on 003 at both thicknesses, first build); a handful of points cannot show calibration and no calibration test is defined (TBD-AC-5) |

## 3. Result on the base-plate drawing (illustrative load)

`con-iso-base_plate-003`: 580 × 290 × 15 mm, S355JR, four Ø30 anchor holes, 100 kN uplift (illustrative, OD-56).

| Quantity | Value |
|---|---|
| Mesh | 34,893 C3D10 elements, 62,584 nodes, size 7.5 to 1.875 mm, minimum scaled Jacobian 0.60 |
| Peak von Mises stress | 986 MPa, near the bore of hole 3 on the bottom face |
| Allowable | 355 MPa (S355JR, t ≤ 16 mm, gamma_M0 = 1.0) |
| Margin | 0.36: `MARGIN_BELOW_ONE` |
| Peak displacement | 2.6 mm |
| Run time | about 8 s meshing, about 70 s CalculiX |

Hand check for plausibility: a 290 × 15 mm strip spanning the 470 mm between anchor lines, simply supported, carrying 100 kN spread over 200 mm, has a bending stress of about 850 MPa (1,080 MPa for a point load). The FE peak of 986 MPa is in that range, so the low margin is real for this illustrative load and not only a mesh artefact.

## 4. Verification

See [phase-4.md](phase-4.md) §5.

## 5. Still open

The mesh convergence reporting rule (OD-57; study in §7), more load-case kinds (compression on grout, shear, moment), bolt and grout modelling, code checks (anchor tension, bolt bearing, EN 1993-1-8), Ansys import (needs a licence, OD-3); for Code_Aster and FEniCSx (§9) the cases each is for, the open licence question (OD-75) and NAFEMS-style benchmarks; the FMEA owner, scale and report listing (OD-76). Block 7: more design variables, non-prismatic parts, other load-case kinds, PINN/ROM (OD-16), the mesh method for DoE points (OD-65), a calibration test for the intervals (TBD-AC-5), a hold-out error within target on 006.

## 6. Block 7: Surrogate and failure envelope (2026-11-27)

Plan Phase 5 Surrogate tasks 1-4, §4.2 block 7; acceptance-criteria.md §6 AC-P5-02 and AC-P5-03; method OD-16 (the plan's GP family; the deck prefers PINN or ROM, plan-vs-deck D9). [blocks/b7_surrogate/README.md](../../blocks/b7_surrogate/README.md).

Built: `blocks/b7_surrogate`. It accepts `margins`, `solver_runs`, `step`, `design_graph` and produces `envelope` (`Envelopes`, schema 0.1.0, `contracts/src/edp_contracts/artifacts/envelope.py`).

- **DoE.** A SciPy QMC Latin hypercube (seed 2026) over thickness: 0.8 to 2.0 times the run's thickness, clipped to the material's thickest yield band. 6 training points and 3 hold-out points, the hold-out points taken from the interior. Each point is one Gmsh plus CalculiX solve through block 6 code (`calculix.mesh_step(z_scale)`, `mesh_sizes`, `mesh_check`, `SolverConnectors._uplift`, `packs.material` per thickness). Up to 8 solves run at once, thinnest first, with one retry. All settings in `domain_packs/construction/doe.json`, starting values (OD-65).
- **Prismatic check.** Each mesh's z-extent must equal the thickness, there must be a top face, and the bores must run through; otherwise the run passes through with `GEOMETRY_NOT_PRISMATIC`. Block 6's mesher now finds the bore and top sets before the stretch and maps them through it; block 7 recovers them from the mesh only as a fallback (no longer needed on the demo or test plate).
- **Inverted elements.** Seen at some stretch factors in the first build (CalculiX "nonpositive jacobian"). Every mesh now goes through block 6's mesh check (§8). With `per_thickness`, if every re-mesh factor still leaves inverted elements, the unstretched solid is meshed and the mesh stretched, an affine map that cannot invert an element. Both cases are logged per point.
- **Surrogate.** A GP (linear + RBF + white noise) on log(peak von Mises per kN) against log thickness. Hold-out error is the maximum relative error of the predicted peak stress (TBD-AC-5). The 90 % interval is the GP predictive std combined with the leave-one-out scatter of the interior training points. Coverage is reported with its count; calibration is not claimed.
- **Envelope.** Margin = allowable(t) / predicted stress(t). Outputs: a curve with band and capacity at margin 1, the boundary at margin 1.0 (deck slide 53) with its band, CalculiX spot checks at the boundary and band edges, and Sobol S1/ST (SALib) over thickness and load (0.5 to 1.5 times the load).
- **Registry.** The fitted GP is registered in a local MLflow file store under `EDP_DATA_DIR/mlflow` with params, metrics and the training-data hash. Telemetry is switched off before import (test). `mlflow-skinny` and `databricks-sdk` are licence exceptions pending sign-off (OD-64).
- **Locators.** `load_case_row` and the thickness dimension's source; `solver_run_id` and `model_version` (STEP URI, hash, z_scale) on every DoE point.
- **Flags.** `SURROGATE_ERROR_ABOVE_TARGET` and `ENVELOPE_SPOT_CHECK_OUTSIDE_BAND` are review flags, so block 7 stops the run for a person when the hold-out error is above 5 % or a spot check falls outside the band; `ILLUSTRATIVE_LOAD` and `INTERVAL_COVERAGE_SMALL_SAMPLE` are information.

### Results on `con-iso-base_plate-003` (illustrative 100 kN load, OD-56)

All times are from the 14-core development laptop while other builders ran CalculiX at the same time, so they are indicative.

**First build** (2026-11-27, orchestrator with every real block, before the mesh check moved into block 6):

| | 15 mm (drawing) | 30 mm (override) |
|---|---|---|
| Block 7 time | 79.5 s (DoE 66.6 s, spot checks 11.6 s); pipeline to the report stop 136 s | 35.3 s; pipeline 47 s |
| Hold-out error (AC-P5-02, 5 %) | 6.3 %, above target: review stop (worst point 16.07 mm, predicted 926 MPa, solved 871 MPa) | 1.0 % |
| Coverage of the 90 % interval | 6 of 6 | 6 of 6 |
| Boundary, margin 1.0 | 25.2 mm (24.1 to 26.7); solver at 25.2 mm: margin 0.987 | 25.7 mm (24.6 to 26.8) |
| Block 6 against the surrogate at the run's thickness | 0.360 / 0.348 | 1.335 / 1.339 |
| Sobol S1 / ST (thickness; load) | 0.64 / 0.71; 0.29 / 0.36 | 0.39 / 0.43; 0.57 / 0.61 |

**Current code** (2026-11-27, after the block 6 mesh check; a scratch script running block 6 then block 7 on the STEP and design graph from blocks 1, 2, 4 and 5, not the orchestrator), by `doe.json` `solver.mesh_method`:

| Case | `per_thickness` (default) | `one_mesh` |
|---|---|---|
| 003, 15 mm: hold-out error / block 7 time | **3.7 %** (worst 16.07 mm: predicted 903 MPa, solved 871 MPa) / 122 s (DoE 102 s, spot checks 18 s) | below 0.01 % / 252 s |
| 003, 15 mm: boundary | 25.2 mm (24.5 to 26.0) | 26.4 mm (26.40 to 26.43) |
| 003, 15 mm: surrogate against block 6 (0.360) | 0.351 | 0.360 |
| 003, 30 mm: hold-out error / time | 4.1 % / 66 s | below 0.01 % / 36 s |
| 003, 30 mm: boundary; surrogate against block 6 (1.335) | 25.6 mm; 1.344 | 25.7 mm; 1.335 |
| 006, 25 mm, S275JR: hold-out error / time | **8.5 %, above the target** / 28 s | below 0.01 % / 29 s |

The first build's 6.3 % came largely from the 19.59 mm training point, which had been re-meshed finer after inverted elements; with the optimiser it is valid at the rule's own sizes. The rest is mesh scatter between points: each thickness gets its own mesh under block 6's rule and the peak sits on a fixed bore (OD-57). `per_thickness` stays the starting value; `one_mesh` removes the scatter but its interval no longer shows the mesh dependence of the peak, and it doubled block 7's time on the thin plate (OD-65). More training points were not tried. The current code was not re-measured through the orchestrator or the console, so whether plate 003 still stops at block 7 in the demo was not observed (at 3.7 % it does not raise `SURROGATE_ERROR_ABOVE_TARGET`).

AC-P5-02: met on 003 at both thicknesses with the current code; **not met** on 006 (8.5 %). AC-P5-03: coverage observed on 6 points per run; no calibration test is defined (TBD-AC-5), so calibration is not shown.

Verification (builders' runs): `uv run --frozen pytest blocks/b7_surrogate/tests orchestrator/tests/test_construction_slice.py`: 26 passed (first build); after the mesh check, `blocks/b7_surrogate/tests` 28 passed and `test_construction_slice.py` 2 passed; ruff and mypy clean. The construction slice tests run the real block 7 and approve its review stop when it makes one.

## 7. Mesh convergence study (OD-57), 2026-11-26 to 2026-11-27

Plan §7 tracks mesh convergence for solvers with no target (acceptance-criteria.md §6); Phase 5 lists "meshes with quality checks (optional convergence study)". Built `blocks/b6_solvers/src/edp_b6_solvers/convergence.py` (study, maths, CLI) and `eval/src/edp_eval/suites/mesh_convergence.py` (suite over construction golden drawings through blocks 1, 2, 4 and 5; JSON report, no target). Refinement factors and exclusion distances are starting values (OD-57); GCI safety factor 1.25 and the minimum refinement ratio 1.3 come from the published method (Celik et al. 2008), not the plan. Details: [blocks/b6_solvers/README.md](../../blocks/b6_solvers/README.md).

| Drawing | Peak von Mises at factors 1.41 / 1.0 / 0.71 / 0.5 (MPa) | Margin at block 6's mesh (1.0) | Verdict |
|---|---|---|---|
| 003, 15 mm, S355JR | 848.5 / 986.3 / 1042.8 / CalculiX crash | 0.36 (0.42 to 0.34 across levels) | fixed-bore singularity suspected; three levels look convergent (p 2.2, extrapolated 1102 MPa, GCI 7.1 %) but the peak is on the clamped edge |
| 003 at 30 mm | 253.2 / 258.4 / 255.6 / 297.7 | 1.34 (1.16 at 0.5) | suspected; oscillatory divergence |
| 006, 25 mm, S275JR | 29.4 / 33.9 / 33.6 / 41.0 | - | suspected; bores inside the column footprint |
| 000, 40 mm, S275JR | 76.3 / 76.8 / 87.8 / 89.8 | - | suspected |

Peak displacement converges (003: 2.605 to 2.608 mm, GCI 0.0 %). The stress two thicknesses from the bores converges on 000 and 003 at 30 mm (GCI 8.4 % and 1.2 %) but not yet on 003 at 15 mm (GCI 17 %); at one thickness it sits on the zone edge on 003, so it depends on the chosen distance. Block 6's rule produced an inverted curved element on 006 (factor 1.0, min scaled Jacobian -0.03) and 000 (factor 1.41, -0.05); this led to the mesh check in §8. 003 at factor 0.5 crashes CalculiX (Windows access violation, reproduced twice, about 1.1 M DOF, an estimate); the study keeps the coarser levels when a level fails. Suite run 790 to 816 s on the shared 14-core laptop; results repeated exactly on that build. Tests: 18 in `test_b6_convergence.py` (one CalculiX-backed; 16 at the time of the run, then the optimiser test and the default-factor test), 5 in `test_eval_mesh_convergence.py` (builder's run). The figures above were measured before the high-order optimiser added in §8; the study's levels now mesh with it (factor 1.0 is block 6's first mesh), and the study was not re-run. The default factors are now 1.41, 1.0, 0.71 (review 2026-11-27: the code default had been 2.0, 1.41, 1.0).

Open (OD-57): the reporting rule for a margin taken from a fixed-bore peak, for the structural engineer; the candidate is to keep block 6's factor-1.0 margin, label it mesh-dependent, and report displacement and a stress away from the bores beside it.

## 8. Mesh quality check in blocks 6 and 7 (2026-11-27)

Finding: block 6's own mesh of 006 had 3 inverted curved elements (min scaled Jacobian -0.0275), recorded but never checked. Block 7 carried its own re-mesh loop, and the stretched solid lost its node sets because the surfaces became B-splines.

- New module `edp_b6_solvers.mesh_check`, the single copy of the check: Gmsh `Mesh.HighOrderOptimize=1` on every mesh, then a re-mesh at `REMESH_FACTORS` (1.0, 0.95, 0.9; starting values, OD-57) while any element is inverted; `InvalidMeshError` carries every attempt and the first mesh.
- Block 6 flags `MESH_QUALITY` (info when a re-mesh fixed the mesh, review when none did and it solved on its own-size mesh) and records it in `metrics.mesh_check`, the `SolverRun` assumptions and the `MeshInfo` sizes.
- Optimiser measured on 006: inversions gone (min scaled Jacobian 0.303), peak 33.94 MPa unchanged. On 003: identical mesh and peak, 986.25 MPa. Gmsh mode 2 also fixed the inversions but moved the peaks by 0.1 to 0.35 %, so mode 1 was kept.
- `gmsh_mesh.py` classifies the bore and top surfaces before the dilate and maps them through it by stretched centre of mass.
- `calculix.run_ccx` raises `solver_failure` (moved from `convergence.py`): exit code and error lines instead of a cut-off model summary.
- Demo margins unchanged: 003 0.36 at 15 mm and 1.34 at 30 mm; 006 7.81.

Verification (builder's run): `blocks/b6_solvers/tests` 30 passed, `blocks/b7_surrogate/tests` 28 passed, `orchestrator/tests/test_construction_slice.py` 2 passed; ruff and mypy clean. `MeshInfo` has no fields for the re-mesh factor or attempts; they are in `metrics` and the assumptions only (an additive contract field was proposed, not made).

## 9. Code_Aster and FEniCSx connectors, solver selection, FMEA input (2026-11-30)

OD-3 ("all solver"), plan Phase 5 task 3 and plan §4.2 block 6 name Code_Aster and FEniCSx beside CalculiX. Details, tables and call style: [blocks/b6_solvers/README.md](../../blocks/b6_solvers/README.md); setup: [setup guide §3a](../setup/local-environment.md).

**Solver selection.** Block 6 picks the connector from `SOLVERS` in `block.py` by `params["solver"]`: `calculix` (default), `code_aster`, `fenicsx`. An unknown name fails the run with the block flag `UNKNOWN_SOLVER` before meshing; a selected solver that is not installed fails it with `SOLVER_UNAVAILABLE`. The name and the solver's reported version go to `SolverRun.solver` and `solver_version`, the name to `metrics["solver"]`. Block 7 and the convergence study still call CalculiX directly.

**Code_Aster (OD-74).** `edp_b6_solvers/code_aster.py`. conda-forge `code-aster` 18.1.17 `nompi` (win-64 has only 18.1, which Code_Aster's banner calls its development branch), in `~/.edp-tools/conda-aster` with a junction `tools/conda-aster` (path-length limit). GPL-3.0-only AND CECILL-C AND Apache-2.0 AND LGPL-3.0-only, so it runs out of process through `run_aster.bat` and an `.export` file (plan §9). ASTER text mesh, `TETRA10` (corners 2 and 3 swapped against C3D10), `3D` linear elastic, `MECA_STATIQUE` with MUMPS, von Mises `SIEQ_ELGA` at 5 integration points (CalculiX 4); `time_limit` = timeout + 60 s, memory 4096 MB, 1 CPU (starting values).

**FEniCSx (OD-75).** `edp_b6_solvers/fenicsx.py` and `fenicsx_solve.py`. conda-forge `fenics-dolfinx` 0.11.0 on Python 3.12, environment `~/.edp-mamba/envs/fenicsx` with a junction `tools/conda-fenicsx`; DOLFINx, FFCx and UFL are LGPL-3.0-or-later, so the solve runs in its own process. The win-64 build has no PETSc: SciPy SuperLU, Jacobi-CG to 1e-10 on `MemoryError`; forms JIT-compiled with MinGW-w64 GCC 16.2 (`-std=c17`, `-D__STDC_NO_COMPLEX__`) and recompiled every run; Intel MPI as one process with `FI_PROVIDER=tcp`. Vector P2 on the C3D10 mesh, quadrature degree 2 (4 points, as CalculiX), von Mises at those points, loads as nodal forces. The environment brings the Intel MPI runtime `impi_rt` under the Intel Simplified Software License (proprietary) and GCC under GPL-3.0 with the runtime exception: a licence-policy decision is needed (OD-75).

### Results (shared 14-core laptop, illustrative load on plate 003, OD-56)

| Case | CalculiX | Code_Aster | FEniCSx |
|---|---|---|---|
| Cantilever 200 × 20 × 20 mm, 1 kN, tip deflection (Timoshenko 0.95981 mm) | 0.955375 mm (−0.46 %) | 0.955375 mm (−0.46 %; 2e-6 % from CalculiX) | 0.955375 mm (−0.46 %) |
| Cantilever peak von Mises | 157.06 MPa | 151.93 MPa (−3.3 %) | 157.06 MPa |
| Plate 003 peak displacement | 2.60543 mm | 2.60545 mm (+0.0009 %) | 2.6054 mm |
| Plate 003 peak von Mises, margin | 986.25 MPa, 0.36 | 941.00 MPa (−4.6 %), 0.38 | 986.25 MPa, 0.360 (within 1e-5 %) |
| Cantilever solve time | 3.7 s (Code_Aster run) / 2.6 s (FEniCSx run) | 20.0 s (about 15 s start-up) | 10.5 s |
| Plate 003 solve time | 27 to 30 s (Code_Aster run) / 23.1 s (FEniCSx run) | 30 s | 48.9 s (SuperLU 37.3 s) |

The CalculiX times were measured beside each connector at different moments on a shared machine, so they differ. Whole block 6 run on plate 003: 31.5 to 33 s with CalculiX, 34.3 s with Code_Aster.

Reading: displacements agree to round-off because all three solve the same mesh, elements, supports and loads. FEniCSx uses CalculiX's 4-point rule and reproduces its stresses: the same discrete problem, so this verifies the connector, not the model. Code_Aster samples von Mises at 5 points per element; on plate 003 the peak element touches a fixed bore, where the stress is singular, so the −4.6 % is a sampling difference at the singularity and supports the OD-57 reading that the fixed-bore peak depends on how the stress is read as well as on the mesh. AC-P5-01 is met for each connector on the one cantilever case; a NAFEMS-style set is still missing (TBD-AC-5).

### FMEA sheets as a block 6 input (OD-76)

Plan §2.1 lists FMEA sheets among the inputs (I4); acceptance-criteria.md §6 has block 6 take "FMEA sheets parsed for failure modes". Built `edp_b6_solvers/fmea.py` and `domain_packs/construction/fmea.csv`, wired into block 6:

- CSV only (openpyxl is not a dependency; an XLSX file is refused with a message). Columns item, failure_mode, effect, cause, severity, occurrence, detection, rpn, recommended_action, load_case_id, quantity, plus id and illustrative. Ratings are positive integers when given; RPN must equal S × O × D or is computed. Each row is located by the file's SHA-256 and its row number.
- A mode is checked when block 6 produced a margin for its load case and quantity. Otherwise: info flag `FMEA_MODE_NOT_CHECKED` on the row; a load case not in the pack: review flag `FMEA_LOAD_CASE_UNKNOWN`; an illustrative sheet: info `ILLUSTRATIVE_FMEA`; an invalid sheet fails the block (`FMEA_INVALID`). Per-mode results in `metrics["fmea"]`. A pack without a sheet runs as before.
- Construction sheet: BP-FM-01, plate yields under uplift (stress; checked by the margin); BP-FM-02, excessive deflection (displacement; not checked, the pack has no displacement limit). Both illustrative, S/O/D/RPN empty.

Open (OD-76): owner and signer of the sheet, rating scale, XLSX, one mode mapped to several checks, whether block 8 lists FMEA coverage in the report (a report contract decision).

### Verification

Builders reported 12 Code_Aster tests, 6 FEniCSx tests and 11 FMEA tests. Coordinator, 2026-11-30: `uv run --frozen pytest -q blocks/b6_solvers/tests/test_b6_fmea.py blocks/b6_solvers/tests/test_b6_code_aster.py blocks/b6_solvers/tests/test_b6_fenicsx.py orchestrator/tests/test_platform_signoff.py platform/gateway/tests -rs`: exit 0, 69 progress dots and no skips reported (so the Code_Aster and FEniCSx benchmarks ran against the installed solvers); a later `--collect-only` lists 70 tests (13 in `test_b6_code_aster.py`), so a test was added while the code review was in progress. The block 6 suite as a whole, `test_construction_slice.py` and `scripts/ci/run_ci.sh` were not run by the coordinator.

Not done: Code_Aster and FEniCSx beyond linear statics, parallel runs, Code_Aster's stable branch and MED output; block 7 and the convergence study on the selected solver; the cases each extra solver is for.
