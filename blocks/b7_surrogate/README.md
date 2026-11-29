# Block 7: Surrogate and failure envelope

**Status: built for the construction slice (2026-11-27).** One design variable (plate thickness), prismatic plates only. Plan §2.1 (B6 to B7, B7 to O3), §4.2 block 7, Phase 5 Surrogate tasks 1 to 4; acceptance criteria AC-P5-02 and AC-P5-03 (acceptance-criteria.md §6).

## What it does

For each load case block 6 ran:

1. **DoE batch.** A SciPy QMC Latin hypercube (fixed seed) over the plate thickness. The hold-out points are interior points spread evenly through the sorted design. Each point is one CalculiX solve through block 6's connector code (nothing copied): block 6's mesher with its quality check (`edp_b6_solvers.mesh_check`), `SolverConnectors._uplift` for the loads and `packs.material` for the material card at that thickness. How the points are meshed is set by `solver.mesh_method` in `doe.json` (a starting value, OD-65; see "Meshing the DoE points"): `per_thickness` (the default) stretches the block 5 solid along z (`calculix.mesh_step(..., z_scale=t / t_run)`) and meshes it with block 6's element-size rule for that thickness (`mesh_sizes`, OD-57); `one_mesh` meshes the run's thickness once with block 6's rule and stretches that mesh to every point. Solves run in parallel (a thread pool over the Gmsh and CalculiX processes), thinnest plate first, because thin plates mesh finest and take longest. A solve that fails is retried once.
2. **Surrogate.** A scikit-learn `GaussianProcessRegressor` on log(peak von Mises stress per kN) against standardised log(thickness). The kernel is linear (a plate in bending follows a power law of the thickness, a straight line in log-log axes) plus RBF plus white noise. The model is linear elastic, so stress is proportional to load and the load enters exactly. Method: the plan's Gaussian-process family (OD-16). The deck prefers PINN or reduced-order models (plan-vs-deck D9).
3. **Hold-out error and interval.** Hold-out error is the maximum, over the hold-out points, of |predicted − solved| / solved for the peak stress (`holdout_error_definition`; TBD-AC-5). It is compared with AC-P5-02 (at most 5 %). The 90 % interval (AC-P5-03) is the GP predictive standard deviation combined in quadrature with the RMS leave-one-out residual of the interior training points (see "Why the interval is widened"). Coverage is reported over the hold-out and spot-check points with its count (`INTERVAL_COVERAGE_SMALL_SAMPLE`). A handful of points cannot show that the interval is calibrated, so the block does not claim it.
4. **Envelope.** The margin at each thickness is allowable(t) / predicted stress(t) at the load case's load. The allowable follows the material card's yield band (EN 10025-2: 355 MPa up to 16 mm and 345 MPa above, for S355). The block writes a curve with its band, the capacity (load at margin 1, with bounds) and the boundary where the predicted margin crosses 1.0 (deck slide 53: "margin is capacity over demand; 1.0 means failure"). The boundary carries the crossings of the band edges. When the margin does not cross 1.0 inside the range, the boundary is `None` with a note.
5. **Spot checks.** CalculiX runs at the predicted boundary and at the band-edge crossings that fall in the range. Without a crossing, it runs once at the range end nearest the threshold. Each spot check is compared with the band.
6. **Sensitivity.** SALib Sobol indices (Saltelli sampling) of the predicted margin over thickness and load. The load range is a starting value (doe.json).
7. **Registry.** The whole fitted surrogate (`edp_b7_surrogate.surrogate.Surrogate`: the GP with its log-thickness standardisation and leave-one-out widening, not the bare GP; review 2026-11-27) is pickled and registered in a local MLflow folder store (`<EDP_DATA_DIR>/mlflow`, never a network URI). The registration records params (including `input_centre`, `input_spread`, `loo_rmse` and the transforms, so the median can be rebuilt from the bare GP), metrics and the training-data hash (`training_data_version`), and its URI is `models:/edp-b7-<pack>-<load case>/<version>` (plan Phase 5: "surrogates registered in MLflow with training data versions"). Telemetry is switched off before MLflow is imported (`MLFLOW_DISABLE_TELEMETRY`, `DO_NOT_TRACK`; there is a test). If MLflow fails, the envelope is still written, with `registry_uri` set to None and the info flag `REGISTRY_UNAVAILABLE`.

## Inputs and outputs

| | |
|---|---|
| Accepts | `margins`, `solver_runs` (block 6), `step` (block 5), `design_graph` (block 2) |
| Produces | `envelope` (`edp_contracts.artifacts.envelope.Envelopes`, schema 0.1.0): one `Envelope` per load case |
| Settings | `domain_packs/<pack>/doe.json` |
| Locators | `load_case_row`: the load-case file hash and case id (`packs.locator`). `DesignVariable.source`: the drawing's thickness dimension. Every `DoEPoint` records `solver_run_id` and `model_version` (STEP URI, STEP hash and `z_scale`) |
| Metrics | range, point counts, per-solve seconds and element counts (and retries), DoE and spot-check seconds, total seconds, hold-out error, coverage with count, boundary, kernel, MLflow run, and `block6_check` (the surrogate at the run's own thickness against block 6's solve there, which is not a training point) |

Flags:

| Code | Severity | When |
|---|---|---|
| `SURROGATE_ERROR_ABOVE_TARGET` | review | hold-out error above 5 % (AC-P5-02) |
| `ENVELOPE_SPOT_CHECK_OUTSIDE_BAND` | review | a spot-check solve falls outside the band |
| `DOE_POINT_FAILED` | review | a solve failed twice; the remaining points are used |
| `ILLUSTRATIVE_LOAD` | info | the load case is illustrative (OD-56) |
| `INTERVAL_COVERAGE_SMALL_SAMPLE` | info | always: coverage with its count; too few points to show calibration |
| `BOUNDARY_NOT_IN_RANGE`, `ENVELOPE_RANGE_CLIPPED`, `REGISTRY_UNAVAILABLE`, `LOAD_CASE_UNSUPPORTED` | info | as named |

The status comes from non-info flags only. The block passes the run through (ADR-0010) when the run names no domain pack, when an upstream block was skipped, when the pack has no `doe.json` (`NO_DOE_SETTINGS`), when no supported load case was run, or when the solid is not a plate prismatic along z (`GEOMETRY_NOT_PRISMATIC`). It fails if CalculiX or Gmsh is missing, or if fewer than 3 training points were solved.

## Starting values (not plan values, OD-65)

`domain_packs/construction/doe.json`:

| Setting | Value |
|---|---|
| Thickness range | 0.8 to 2.0 times the run's thickness, clipped to the thickest yield band of the grade (40 mm for S355) |
| Points | 6 training + 3 hold-out, seed 2026; spot checks at the boundary and band edges |
| Curve | 31 points |
| Sensitivity | load from 0.5 to 1.5 times the load case's load; SALib N = 1024 (4,096 evaluations) |
| Concurrency | 8 solves at once |
| Mesh method | `per_thickness` (block 6's size rule at each point's thickness); `one_mesh` is the measured alternative (see "Meshing the DoE points") |

The kernel bounds (RBF length scale at least half the spread of the training inputs) and the leave-one-out widening of the interval are method choices recorded under OD-65.

## Why the interval is widened

With six training points the GP interpolates them and its noise term drops to its floor. On the demo plate the bare GP band was about ±1 % wide. The real point-to-point scatter is several per cent, because each thickness gets its own mesh under block 6's size rule, and the peak at a fixed bore edge is mesh-sensitive. Only 3 of 6 checks fell inside the bare band. The leave-one-out term measures that scatter. Range-end points are left out of it, because leaving one out would be an extrapolation the envelope never makes.

## Limits

- One design variable, thickness. Length, width, holes, material and load case stay as the run has them.
- Prismatic plates only. The thickness is varied by stretching the solid along z, so each mesh is checked: the z-extent must equal the thickness, there must be a top face, and the bores must run through. Any other solid passes through.
- Node sets. A non-uniform stretch turns OpenCASCADE planes and cylinders into B-splines, so their surface type is lost. Block 6's mesher (`gmsh_mesh.py`) therefore finds the bores and the top face on the solid as imported and maps each surface through the stretch by its centre of mass (exact for planes and for cylinders whose axes run along z). If a set still comes back empty, the block recovers it from the mesh (`recover_sets`: boundary faces on the top plane form the top face; boundary faces off the top, bottom and outer side planes form the bores); the solve log marks such a point `sets_recovered`. On the demo plate and the test plate no set is recovered any more.
- Inverted elements. Second-order elements can fold where mid-edge nodes are placed on curved bores (before this round: at 19.59 mm on the demo plate, CalculiX stopped with "nonpositive jacobian"). Every mesh goes through block 6's check (`edp_b6_solvers.mesh_check`, one copy, used by block 6 and block 7): Gmsh's high-order optimiser (`Mesh.HighOrderOptimize = 1`, which moves only the nodes of poor elements), then a re-mesh at 0.95 and 0.9 times the sizes while any element is still inverted (starting values, OD-57 and OD-65). The factor used is in the solve log (`mesh_size_factor`) and an assumption line says so. With `per_thickness`, if every factor still gives inverted elements, the unstretched solid is meshed and the mesh itself is stretched (`mesh_method: stretched_mesh` in the solve log). With the optimiser on, the 19.59 mm point of the demo plate is valid at block 6's own sizes (no re-mesh).
- `base_plate_uplift` load cases only. Linear elastic, as block 6.
- Mesh scatter with `per_thickness`: each point uses block 6's size rule for its own thickness, so that the surrogate matches what block 6 computes when it is re-run at that thickness. The cost is scatter between points (OD-57).

## Meshing the DoE points (OD-65)

The hold-out error on the demo plate at 15 mm was 6.3 % against the 5 % target (AC-P5-02). Two causes, both in the meshes: the 19.59 mm training point had inverted elements and was re-meshed at 0.95 times block 6's sizes, which raised its fixed-bore peak from what the size rule gives (666 MPa then, 631 MPa at the rule's own sizes now); and each point has its own mesh, while the peak sits on a singular fixed-bore edge (OD-57). Measured 2026-11-27 with block 6 then block 7 on the STEP and design graph that blocks 1, 2, 4 and 5 make from `con-iso-base_plate-003.dxf` and `-006.dxf` (a scratch script, not the orchestrator), 14-core laptop shared with other CalculiX runs, so the times are indicative:

| Case | `per_thickness` (default) | `one_mesh` |
|---|---|---|
| 003, 15 mm: hold-out error | **3.7 %** (worst 16.07 mm: predicted 903 MPa, solved 871 MPa) | below 0.01 % |
| 003, 15 mm: block 7 time | 122 s (DoE 102 s, spot checks 18 s) | 252 s (DoE 177 s, spot checks 73 s): every point has the 34,893 elements of the 15 mm mesh, so 9 points need two waves of 8 |
| 003, 15 mm: boundary (margin 1.0) | 25.2 mm, band 24.5 to 26.0 mm | 26.4 mm, band 26.40 to 26.43 mm |
| 003, 15 mm: against block 6 (0.360) | surrogate 0.351, inside the interval | 0.360 (the 15 mm mesh is block 6's mesh) |
| 003, 30 mm (override): hold-out error, time | 4.1 %, 66 s | below 0.01 %, 36 s |
| 003, 30 mm: boundary; against block 6 (1.335) | 25.6 mm; surrogate 1.344 | 25.7 mm; 1.335 |
| 006, 25 mm, S275JR: hold-out error, time | **8.5 %, above the target**, 28 s | below 0.01 %, 29 s |

`per_thickness` stays the starting value: it meets the target on the demo plate at both thicknesses within about 2 minutes, and each point is what block 6 gives when re-run at that thickness. `one_mesh` removes the scatter (it meets the target on 006 too), but its interval then collapses to the surrogate's own fit, which does not show the mesh dependence of the fixed-bore peak (the solver at 29.2 mm on 003 gives 286 MPa on the stretched 15 mm mesh against 274 MPa on its own mesh), and on the thin demo plate it doubled the block 7 time. The choice between the two is open under OD-65; more training points were not tried.

## How it was measured

A short script drove the orchestrator with every real block and the construction pack on `eval/golden/data/construction/con-iso-base_plate-003.dxf` (580 × 290 × 15 mm, S355JR, 100 kN illustrative uplift) into fresh data folders (`var/b7-check`, `var/b7-check30`), approving each review stop. Laptop with 14 cores, 2026-11-27, with other CalculiX jobs running at the same time. These numbers are from before the mesh check moved into block 6 and before the mesher kept its node sets through the stretch; the current numbers are in "Meshing the DoE points".

| | Drawing value, 15 mm | Re-run at 30 mm (override) |
|---|---|---|
| Range, points | 12 to 30 mm; 6 training, 3 hold-out, 3 spot checks, none failed | 24 to 40 mm (clipped to the 40 mm yield band); 6 + 3 + 3, none failed |
| Block 7 time | 79.5 s (DoE 66.6 s, spot checks 11.6 s); whole pipeline to the report stop 136 s | 35.3 s; whole pipeline 47 s |
| Hold-out error (AC-P5-02, 5 %) | **6.3 %, above the target** (`SURROGATE_ERROR_ABOVE_TARGET`, a review stop); the worst point is 16.07 mm, predicted 926 MPa, solved 871 MPa | 1.0 %, within the target |
| Interval coverage | 6 of 6 hold-out and spot-check results inside the 90 % interval | 6 of 6 |
| Boundary (margin 1.0) | 25.2 mm, band 24.1 to 26.7 mm; solver at 25.2 mm: margin 0.987 | 25.7 mm, band 24.6 to 26.8 mm |
| Against block 6 at the run's thickness | block 6 0.360, surrogate 0.348, block 6 inside the interval | block 6 1.335, surrogate 1.339, inside the interval |
| Mesh handling | one point (19.59 mm) re-meshed at 0.95 times the sizes | three points (35.5 to 39.3 mm) meshed unstretched and the mesh stretched |
| Sobol S1 / ST (thickness; load) | 0.64 / 0.71; 0.29 / 0.36 | 0.39 / 0.43; 0.57 / 0.61 |

The two runs agree on the boundary within their bands. The hold-out error at 15 mm comes from mesh scatter between points (each thickness has its own mesh under block 6's size rule, and the peak sits at a bore edge, OD-57), which is largest for the thin, finely meshed plates. Tests: `uv run --frozen pytest blocks/b7_surrogate/tests` (fake-solver unit tests, plus one CalculiX test on a 250 × 250 × 25 mm plate that is skipped without the tools) and `orchestrator/tests/test_construction_slice.py`.
