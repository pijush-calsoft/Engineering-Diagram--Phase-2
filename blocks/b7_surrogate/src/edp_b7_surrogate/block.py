"""Block 7, Surrogate and failure envelope, as a plug-in (plan §2.1 B6 to B7 and B7 to O3, §4.2
block 7, Phase 5 Surrogate tasks 1 to 4): ``margins`` + ``solver_runs`` + ``step`` + ``design_graph``
in, ``envelope`` out.

For each load case block 6 ran:

1. DoE: a SciPy QMC Latin hypercube over the plate thickness, range and counts from the domain
   pack's ``doe.json`` (starting values, OD-65); one CalculiX solve per point through block 6's
   connector code, run concurrently (``solve.calculix_solver``; ``solver.mesh_method`` in doe.json picks
   one mesh per thickness or one stretched mesh for all points).
2. Surrogate: a scikit-learn Gaussian process on log(peak von Mises stress per kN) vs log(thickness)
   (plan's GP family, OD-16; the deck prefers PINN or reduced-order models, plan-vs-deck D9). Hold-out
   error against AC-P5-02 (at most 5 %) and the observed coverage of the 90 % interval (AC-P5-03).
3. Envelope: predicted margin with its band across the range, the thickness where it crosses 1.0
   (deck slide 53), and the load capacity at margin 1; solver spot checks at the predicted boundary
   and the band edges.
4. Sensitivity: SALib Sobol indices of the predicted margin over thickness and load.
5. The fitted model is registered in a local MLflow store with the training-data hash.

Runs without a domain pack, with a skipped upstream block, without ``doe.json`` in the pack, or with
a solid that is not a plate prismatic along z, pass through (ADR-0010).
"""

import hashlib
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from edp_b6_solvers import calculix, packs
from edp_b6_solvers.block import ASSUMPTIONS as SOLVER_ASSUMPTIONS
from edp_b6_solvers.block import _hole_diameters, _outline, timeout_s
from edp_b7_surrogate import registry
from edp_b7_surrogate import surrogate as sg
from edp_b7_surrogate.settings import Settings
from edp_b7_surrogate.solve import (
    NotPrismaticError,
    PointResult,
    SolveContext,
    SolveFn,
    calculix_solver,
    material_moduli,
    step_sha256,
)
from edp_contracts import Artifact, BlockRequest, BlockResult, Flag, SourceLocator
from edp_contracts.artifacts.design_graph import DesignGraph
from edp_contracts.artifacts.envelope import (
    SCHEMA_VERSION,
    Boundary,
    DesignVariable,
    DoEPoint,
    Envelope,
    EnvelopePoint,
    Envelopes,
    Sensitivity,
    SurrogateFit,
)
from edp_contracts.artifacts.solver_runs import SolverRuns
from edp_kit import ArtifactStore, OverrideError, overrides, pass_through, skip_reason

SolverFactory = Callable[[SolveContext], SolveFn]
Outcome = PointResult | Exception
SUPPORTED_KINDS = {"base_plate_uplift"}
LOAD_KEY = "axial_tension_kN"


@dataclass
class _CaseFit:
    model: sg.Surrogate
    train: list[tuple[float, PointResult]]
    holdout: list[tuple[float, PointResult]]
    holdout_error: float | None
    boundary: sg.BoundaryResult
    spot_targets: list[float]


@dataclass
class _Run:
    """What every load case of one block run shares."""

    req: BlockRequest
    pack_name: str
    settings: Settings
    cases: packs.PackFile
    allowable: Callable[[float], float]
    low: float
    high: float
    nominal: float
    overrides: dict[str, float]
    thickness_source: SourceLocator | None
    recovered: bool
    remeshed: bool
    stretched_fallback: bool
    runs: SolverRuns
    spots: dict[float, Outcome]


class Surrogate:
    name = "b7_surrogate"
    version = "0.1.0"
    accepts = {"margins", "solver_runs", "step", "design_graph"}
    produces = {"envelope"}

    def __init__(
        self,
        store: ArtifactStore | None = None,
        solver_factory: SolverFactory | None = None,
        registry_dir: Path | None = None,
    ) -> None:
        self._store = store
        self._solver_factory = solver_factory or calculix_solver
        self._registry_dir = registry_dir

    @property
    def store(self) -> ArtifactStore:
        if self._store is None:
            from edp_fabric import FabricStore  # entry-point loading: local Fabric (ADR-0008)

            data_dir = os.environ.get("EDP_DATA_DIR")
            if not data_dir:
                raise RuntimeError("Surrogate needs a store, or EDP_DATA_DIR set to the local data folder")
            self._store = FabricStore(Path(data_dir) / "fabric")
        return self._store

    def registry_dir(self) -> Path | None:
        if self._registry_dir is not None:
            return self._registry_dir
        data_dir = os.environ.get("EDP_DATA_DIR")
        return Path(data_dir) / "mlflow" if data_dir else None

    def run(self, req: BlockRequest) -> BlockResult:
        started = time.perf_counter()
        reason = skip_reason(req)
        if reason:
            return pass_through(self.name, self.produces, req, reason)
        pack_name = str(req.params["domain_pack"])
        warm = threading.Thread(target=_warm_imports, name="edp-b7-imports", daemon=True)
        warm.start()
        by_kind = {k: [a for a in req.inputs if a.kind == k] for k in self.accepts}
        if not by_kind["solver_runs"] or not by_kind["step"] or not by_kind["design_graph"]:
            return self._fail(
                req, "MISSING_INPUT", "block 7 needs block 6's solver runs, the STEP and the graph"
            )
        try:
            materials = packs.load(pack_name, "materials.json")
            cases = packs.load(pack_name, "load_cases.json")
        except packs.PackError as exc:
            return self._fail(req, "DOMAIN_PACK_MISSING", str(exc))
        try:
            doe_file = packs.load(pack_name, "doe.json")
        except packs.PackError:
            return self._skip(
                req, "NO_DOE_SETTINGS", f"domain pack {pack_name!r} has no doe.json for block 7"
            )
        try:
            settings = Settings.from_pack(doe_file)
        except packs.PackError as exc:
            return self._fail(req, "BAD_DOE_SETTINGS", str(exc))

        graph = DesignGraph.model_validate_json(self.store.read(by_kind["design_graph"][0].uri))
        outline = _outline(graph)
        try:
            ov = overrides(req)
        except OverrideError as exc:
            return self._fail(req, "BAD_OVERRIDE", str(exc))
        outline.update(ov)  # the STEP was built with the run's overrides (block 4), as in block 6
        runs = SolverRuns.model_validate_json(self.store.read(by_kind["solver_runs"][0].uri))
        if "thickness" not in outline or not runs.runs:
            return self._fail(
                req, "MISSING_INPUT", "no plate thickness in the design graph, or no solver run"
            )
        nominal = outline["thickness"]
        grade = runs.runs[0].material.grade

        flags: list[Flag] = []
        ran = {r.load_case_id for r in runs.runs}
        selected = []
        for lc in cases.data["load_cases"]:
            if lc["id"] not in ran:
                continue
            if lc["kind"] not in SUPPORTED_KINDS:
                flags.append(
                    Flag(
                        code="LOAD_CASE_UNSUPPORTED",
                        message=f"{lc['id']}: block 7 has no envelope for load case kind {lc['kind']}",
                        target=cases.locator(lc["id"]),
                        severity="info",
                    )
                )
                continue
            selected.append(lc)
        if not selected:
            return self._skip(
                req, "NO_LOAD_CASE", "no load case block 6 ran has a kind block 7 supports", flags
            )

        def allowable(t: float) -> float:
            card = packs.material(materials, grade, t)
            return card.fy / card.gamma_M0

        thickest = _thickest_band(materials, grade)
        low, high = nominal * settings.low_factor, nominal * settings.high_factor
        if high > thickest:
            flags.append(
                Flag(
                    code="ENVELOPE_RANGE_CLIPPED",
                    message=f"thickness range clipped at {thickest:g} mm, the thickest yield band of {grade} "
                    f"in the pack (wanted up to {high:g} mm)",
                    target=materials.locator(f"{grade}@t<={thickest:g}"),
                    severity="info",
                )
            )
            high = thickest
        if high <= low or nominal > thickest:
            return self._skip(
                req,
                "ENVELOPE_RANGE_EMPTY",
                f"no thickness range above {low:g} mm in the material card",
                flags,
            )
        train_t, hold_t = sg.design(low, high, settings.train_points, settings.holdout_points, settings.seed)

        step_art = by_kind["step"][0]
        step_bytes = self.store.read(step_art.uri)
        solve_log: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="edp-b7-") as tmp:
            step_file = Path(tmp) / "model.step"
            step_file.write_bytes(step_bytes)
            ctx = SolveContext(
                step_file=step_file,
                step_uri=step_art.uri,
                step_sha256=step_sha256(step_bytes),
                nominal_thickness=nominal,
                outline=outline,
                holes=_hole_diameters(graph),
                load_cases=selected,
                youngs_modulus=material_moduli(materials, grade),
                timeout=timeout_s(),
                mesh_method=settings.mesh_method,
            )
            solve = self._solver_factory(ctx)
            t_doe = time.perf_counter()
            doe, retried = _solve_all(solve, [*train_t, *hold_t], settings.max_parallel_solves)
            doe_seconds = time.perf_counter() - t_doe
            stop = self._stop_on(req, doe, flags)
            if stop is not None:
                return stop
            solve_log += [_log(doe[t], t, "train", retried) for t in train_t]
            solve_log += [_log(doe[t], t, "holdout", retried) for t in hold_t]
            flags += [
                Flag(code="DOE_POINT_FAILED", message=f"thickness {t:.3f} mm: {_why(r)}", severity="review")
                for t, r in doe.items()
                if isinstance(r, Exception)
            ]
            # Two threads importing parts of one package at once can see it half initialised; wait.
            warm.join()
            fits: dict[str, _CaseFit] = {}
            for lc in selected:
                fit = _fit_case(lc, train_t, hold_t, doe, allowable, settings, low, high)
                if fit is None:
                    failed = [r for t, r in doe.items() if t in train_t and isinstance(r, Exception)]
                    causes = sorted({_why(r) for r in failed})
                    why = f"; {len(failed)} failed: {' | '.join(causes)}"[:600] if failed else ""
                    msg = f"{lc['id']}: fewer than 3 training points solved{why}"
                    # The DOE_POINT_FAILED flags say which points failed and why; a failed result keeps them.
                    return self._fail(req, "SURROGATE_FAILED", msg, flags)
                fits[lc["id"]] = fit
            spot_t = sorted({_key(t) for f in fits.values() for t in f.spot_targets})
            t_spot = time.perf_counter()
            spots, spot_retried = _solve_all(solve, spot_t, settings.max_parallel_solves)
            spot_seconds = time.perf_counter() - t_spot
            stop = self._stop_on(req, spots, flags)
            if stop is not None:
                return stop
            solve_log += [_log(spots[t], t, "spot_check", spot_retried) for t in spot_t]
            flags += [
                Flag(code="DOE_POINT_FAILED", message=f"spot check {t:.3f} mm: {_why(r)}", severity="review")
                for t, r in spots.items()
                if isinstance(r, Exception)
            ]

        shared = _Run(
            req=req,
            pack_name=pack_name,
            settings=settings,
            cases=cases,
            allowable=allowable,
            low=low,
            high=high,
            nominal=nominal,
            overrides=ov,
            thickness_source=_thickness_source(graph),
            recovered=any(
                isinstance(r, PointResult) and r.sets_recovered for r in [*doe.values(), *spots.values()]
            ),
            remeshed=any(
                isinstance(r, PointResult) and r.mesh_size_factor != 1.0
                for r in [*doe.values(), *spots.values()]
            ),
            stretched_fallback=settings.mesh_method == "per_thickness"
            and any(
                isinstance(r, PointResult) and r.mesh_method == "stretched_mesh"
                for r in [*doe.values(), *spots.values()]
            ),
            runs=runs,
            spots=spots,
        )
        envelopes: list[Envelope] = []
        case_metrics: list[dict[str, Any]] = []
        for lc in selected:
            env, m, case_flags = self._envelope(shared, lc, fits[lc["id"]])
            envelopes.append(env)
            case_metrics.append(m)
            flags.extend(case_flags)

        doc = Envelopes(envelopes=envelopes)
        uri = self.store.write(req.run_id, self.name, "envelope.json", doc.model_dump_json().encode())
        metrics: dict[str, Any] = {
            "thickness_mm": nominal,
            "range_mm": [round(low, 4), round(high, 4)],
            "overrides": ov,
            "doe_settings": f"{doe_file.path.parent.name}/{doe_file.path.name}@{doe_file.sha256[:12]}",
            "points": {
                "train": len(train_t),
                "holdout": len(hold_t),
                "spot_check": len(spot_t),
                "failed": sum(1 for s in solve_log if "error" in s),
            },
            "max_parallel_solves": settings.max_parallel_solves,
            "mesh_method": settings.mesh_method,
            "solves": solve_log,
            "doe_seconds": round(doe_seconds, 2),
            "spot_check_seconds": round(spot_seconds, 2),
            "total_seconds": round(time.perf_counter() - started, 2),
            "node_sets_recovered": shared.recovered,
            "load_cases": case_metrics,
        }
        status = "needs_review" if any(f.severity in ("review", "block") for f in flags) else "ok"
        out = Artifact(kind="envelope", uri=uri, schema_version=SCHEMA_VERSION, sources=[*step_art.sources])
        return BlockResult(run_id=req.run_id, status=status, outputs=[out], flags=flags, metrics=metrics)

    def _envelope(
        self, run: _Run, lc: dict[str, Any], fit: _CaseFit
    ) -> tuple[Envelope, dict[str, Any], list[Flag]]:
        lc_id, load = lc["id"], float(lc[LOAD_KEY])
        model, allowable, settings = fit.model, run.allowable, run.settings
        flags: list[Flag] = []
        row = run.cases.locator(lc_id)
        if lc.get("illustrative"):
            flags.append(
                Flag(
                    code="ILLUSTRATIVE_LOAD",
                    message=f"{lc_id} is an illustrative load, not a design value (OD-56); "
                    "so is its envelope",
                    target=row,
                    severity="info",
                )
            )

        points = [_point(t, r, lc_id, load, allowable, "train") for t, r in fit.train]
        checks: list[tuple[float, float]] = []  # (thickness, solved stress): hold-out and spot checks
        for t, r in fit.holdout:
            points.append(_point(t, r, lc_id, load, allowable, "holdout", model))
            checks.append((t, r.cases[lc_id].max_von_mises_MPa))
        outside: list[float] = []
        for t in fit.spot_targets:
            spot = run.spots.get(_key(t))
            if not isinstance(spot, PointResult):
                continue
            s = spot.cases[lc_id].max_von_mises_MPa
            points.append(_point(t, spot, lc_id, load, allowable, "spot_check", model))
            checks.append((t, s))
            if not sg.inside_interval(model, [t], [s], load)[0]:
                outside.append(t)
        inside = (
            sg.inside_interval(model, [c[0] for c in checks], [c[1] for c in checks], load) if checks else []
        )
        coverage = sum(inside) / len(inside) if inside else None

        if fit.holdout_error is not None and fit.holdout_error > sg.HOLDOUT_TARGET:
            flags.append(
                Flag(
                    code="SURROGATE_ERROR_ABOVE_TARGET",
                    message=f"{lc_id}: hold-out error {fit.holdout_error:.1%} is above the AC-P5-02 "
                    f"target of {sg.HOLDOUT_TARGET:.0%}; the envelope is indicative only",
                    target=row,
                )
            )
        flags += [
            Flag(
                code="ENVELOPE_SPOT_CHECK_OUTSIDE_BAND",
                message=f"{lc_id}: the solver result at thickness {t:.2f} mm falls outside the "
                f"{sg.INTERVAL_LEVEL:.0%} prediction band",
                target=row,
            )
            for t in outside
        ]
        flags.append(
            Flag(
                code="INTERVAL_COVERAGE_SMALL_SAMPLE",
                message=f"{lc_id}: {sum(inside)} of {len(inside)} hold-out and spot-check results inside the "
                f"{sg.INTERVAL_LEVEL:.0%} interval; too few points to show calibration (AC-P5-03, TBD-AC-5)",
                target=row,
                severity="info",
            )
        )
        if fit.boundary.value is None:
            flags.append(
                Flag(
                    code="BOUNDARY_NOT_IN_RANGE",
                    message=f"{lc_id}: {fit.boundary.note}",
                    target=row,
                    severity="info",
                )
            )

        training_version = _training_version(fit.train, lc_id)
        registry_uri, reg_info, reg_flag = self._register(run, lc_id, fit, coverage, training_version)
        if reg_flag is not None:
            flags.append(reg_flag)

        s1, st, n_sobol = sg.sobol(
            model,
            allowable,
            (run.low, run.high),
            (load * settings.load_low_factor, load * settings.load_high_factor),
            settings.sobol_base_samples,
            settings.seed,
        )
        curve_t = np.linspace(run.low, run.high, settings.curve_points)
        curve = sg.margin_curve(model, curve_t, allowable, load)
        env = Envelope(
            load_case_id=lc_id,
            load_case_row=row,
            illustrative_load=bool(lc.get("illustrative")),
            quantity="stress",
            variables=[
                DesignVariable(
                    name="thickness",
                    unit="mm",
                    low=run.low,
                    high=run.high,
                    nominal=run.nominal,
                    source=run.thickness_source,
                )
            ],
            doe_method="SciPy QMC Latin hypercube over thickness (one variable); hold-out points drawn from "
            "its interior points; spot checks at the predicted boundary and the band edges",
            points=points,
            surrogate=SurrogateFit(
                method=sg.METHOD,
                target=sg.TARGET,
                train_points=len(fit.train),
                holdout_points=len(fit.holdout),
                holdout_error=fit.holdout_error,
                holdout_error_definition=sg.HOLDOUT_ERROR_DEFINITION,
                interval_level=sg.INTERVAL_LEVEL,
                interval_coverage=coverage,
                registry_uri=registry_uri,
                training_data_version=training_version,
            ),
            sensitivity=Sensitivity(
                method="SALib Sobol (Saltelli sampling) on the surrogate; load range from doe.json (OD-65)",
                output="margin",
                first_order={"thickness": s1["thickness"], LOAD_KEY: s1["load"]},
                total_order={"thickness": st["thickness"], LOAD_KEY: st["load"]},
                samples=n_sobol,
            ),
            curve=[
                EnvelopePoint(
                    inputs={"thickness": float(curve.thickness[i])},
                    predicted_margin=float(curve.margin[i]),
                    margin_low=float(curve.margin_low[i]),
                    margin_high=float(curve.margin_high[i]),
                    capacity={
                        LOAD_KEY: float(curve.capacity[i]),
                        f"{LOAD_KEY}_low": float(curve.capacity_low[i]),
                        f"{LOAD_KEY}_high": float(curve.capacity_high[i]),
                    },
                )
                for i in range(len(curve_t))
            ],
            boundaries=[
                Boundary(
                    variable="thickness",
                    threshold=sg.THRESHOLD,
                    value=fit.boundary.value,
                    value_low=fit.boundary.value_low,
                    value_high=fit.boundary.value_high,
                    note=fit.boundary.note,
                )
            ],
            assumptions=_assumptions(
                run.overrides, run.recovered, run.remeshed, run.settings.mesh_method, run.stretched_fallback
            ),
        )

        metrics: dict[str, Any] = {
            "load_case": lc_id,
            "holdout_error": fit.holdout_error,
            "interval_coverage": coverage,
            "coverage_points": len(inside),
            "coverage_inside": sum(inside),
            "boundary_mm": fit.boundary.value,
            "boundary_band_mm": [fit.boundary.value_low, fit.boundary.value_high],
            "kernel": model.kernel,
            "registry_uri": registry_uri,
            **reg_info,
            "block6_check": _block6_check(run, lc_id, model),
        }
        return env, metrics, flags

    def _register(
        self, run: _Run, lc_id: str, fit: _CaseFit, coverage: float | None, training_version: str
    ) -> tuple[str | None, dict[str, Any], Flag | None]:
        """Register the fitted surrogate in MLflow; any failure leaves the envelope intact with an info flag.

        The whole ``Surrogate`` is pickled, not only the scikit-learn GP: the GP was trained on
        standardised log thickness and its interval is widened by the leave-one-out scatter, both held by
        the wrapper, so the bare GP cannot reproduce the envelope (review 2026-11-27). The transform and
        the widening are also logged as params for a reader without this package."""
        folder = self.registry_dir()
        try:
            if folder is None:
                raise RuntimeError("no data folder for the MLflow store (EDP_DATA_DIR unset)")
            reg = registry.register(
                folder,
                registry.model_name(run.pack_name, lc_id),
                fit.model,
                params={
                    "input_transform": "x = (ln(thickness_mm) - input_centre) / input_spread",
                    "input_centre": fit.model.input_centre,
                    "input_spread": fit.model.input_spread,
                    "output_transform": "stress_MPa = exp(gp) * load_kN",
                    "interval_widening": "std = sqrt(gp_std^2 + loo_rmse^2)",
                    "loo_rmse": fit.model.loo_rmse,
                    "interval_level": fit.model.level,
                    "run_id": run.req.run_id,
                    "load_case_id": lc_id,
                    "method": sg.METHOD,
                    "kernel": fit.model.kernel,
                    "target": sg.TARGET,
                    "thickness_low_mm": round(run.low, 6),
                    "thickness_high_mm": round(run.high, 6),
                    "train_points": len(fit.train),
                    "holdout_points": len(fit.holdout),
                    "seed": run.settings.seed,
                    "doe_settings_sha256": run.settings.file.sha256,
                },
                metrics={
                    k: v
                    for k, v in {"holdout_error": fit.holdout_error, "interval_coverage": coverage}.items()
                    if v is not None
                },
                tags={
                    "training_data_version": training_version,
                    "edp.block": self.name,
                    "edp.run": run.req.run_id,
                },
            )
        except Exception as exc:  # MLflow problems never cost the envelope
            flag = Flag(
                code="REGISTRY_UNAVAILABLE",
                message=f"{lc_id}: surrogate not registered in MLflow ({type(exc).__name__}: {exc})"[:400],
                severity="info",
            )
            return None, {}, flag
        return reg.registry_uri, {"mlflow_run_id": reg.run_id, "tracking_uri": reg.tracking_uri}, None

    def _stop_on(
        self, req: BlockRequest, results: dict[float, Outcome], flags: list[Flag]
    ) -> BlockResult | None:
        for r in results.values():
            if isinstance(r, calculix.SolverUnavailableError):
                return self._fail(req, r.code, str(r))
        for r in results.values():
            if isinstance(r, NotPrismaticError):
                msg = f"the thickness cannot be varied by stretching the solid along z: {r}"
                return self._skip(req, "GEOMETRY_NOT_PRISMATIC", msg, flags)
        return None

    def _skip(
        self, req: BlockRequest, code: str, message: str, flags: list[Flag] | None = None
    ) -> BlockResult:
        result = pass_through(self.name, self.produces, req, message)
        result.flags.extend([*(flags or []), Flag(code=code, message=message, severity="info")])
        return result

    def _fail(
        self, req: BlockRequest, code: str, message: str, flags: list[Flag] | None = None
    ) -> BlockResult:
        return BlockResult(
            run_id=req.run_id,
            status="failed",
            outputs=[],
            flags=[*(flags or []), Flag(code=code, message=message, severity="block")],
        )


def _warm_imports() -> None:
    """Import scikit-learn, SALib and MLflow while the solver runs. On a busy laptop each import took
    15 to 25 s (2026-11-27); in this thread that time hides behind the DoE solves."""
    try:
        import mlflow.tracking  # noqa: F401  (after edp_b7_surrogate.registry has switched telemetry off)
        import SALib.analyze.sobol  # noqa: F401
        import SALib.sample.sobol  # noqa: F401
        import sklearn.gaussian_process  # noqa: F401
    except Exception:  # the real imports later raise with a proper message
        return


def _key(t: float) -> float:
    """Thickness as a dictionary key: spot-check targets that agree to a nanometre are one solve."""
    return round(t, 6)


def _fit_case(
    lc: dict[str, Any],
    train_t: list[float],
    hold_t: list[float],
    doe: dict[float, Outcome],
    allowable: Callable[[float], float],
    settings: Settings,
    low: float,
    high: float,
) -> _CaseFit | None:
    lc_id, load = lc["id"], float(lc[LOAD_KEY])
    ok = {t: r for t, r in doe.items() if isinstance(r, PointResult) and lc_id in r.cases}
    train = [(t, ok[t]) for t in train_t if t in ok]
    hold = [(t, ok[t]) for t in hold_t if t in ok]
    if len(train) < 3:
        return None
    model = sg.Surrogate(settings.seed).fit(
        [t for t, _ in train], [r.cases[lc_id].max_von_mises_MPa / load for _, r in train]
    )
    err = (
        sg.holdout_error(
            model, [t for t, _ in hold], [r.cases[lc_id].max_von_mises_MPa for _, r in hold], load
        )
        if hold
        else None
    )
    # A dense grid for the crossings: the allowable steps between yield bands, so the margin is not smooth.
    dense = sg.margin_curve(model, np.linspace(low, high, 1001), allowable, load)
    boundary = sg.find_boundary(dense)
    if boundary.value is not None:
        targets = [boundary.value]
        if settings.band_edge_spot_checks:
            targets += [v for v in (boundary.value_low, boundary.value_high) if v is not None]
    else:
        # No crossing in the range: check the range end whose predicted margin is nearest the threshold.
        ends = [
            (abs(float(dense.margin[0]) - sg.THRESHOLD), low),
            (abs(float(dense.margin[-1]) - sg.THRESHOLD), high),
        ]
        targets = [min(ends)[1]]
    return _CaseFit(model, train, hold, err, boundary, targets)


def _solve_all(
    solve: SolveFn, thicknesses: list[float], workers: int
) -> tuple[dict[float, Outcome], set[float]]:
    """Solve every thickness, ``workers`` at a time, thinnest first: thin plates mesh finest and take
    longest, and starting the longest jobs first keeps the wall time near the slowest single solve."""
    order = sorted(set(thicknesses))

    def one(t: float) -> Outcome:
        try:
            return solve(t)
        except Exception as exc:  # recorded per point; missing solvers and geometry errors stop the block
            return exc

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(order) or 1))) as pool:
        out = dict(zip(order, pool.map(one, order), strict=True))
        # One retry for a solver run that failed for its own reasons: a CalculiX run failed once on the
        # demo plate while eight ran at once and passed alone (2026-11-27).
        again = [t for t, r in out.items() if isinstance(r, Exception) and not isinstance(r, _FINAL)]
        for t, r in zip(again, pool.map(one, again), strict=True):
            out[t] = r
    return out, set(again)


_FINAL = (NotPrismaticError, calculix.SolverUnavailableError)


def _log(r: Outcome, t: float, role: str, retried: set[float]) -> dict[str, Any]:
    entry: dict[str, Any] = {"thickness_mm": round(t, 4), "role": role}
    if t in retried:
        entry["retried"] = True
    if isinstance(r, Exception):
        return entry | {"error": _why(r)}
    entry |= {"seconds": r.seconds, "elements": r.mesh_elements}
    if r.mesh_size_factor != 1.0:
        entry["mesh_size_factor"] = r.mesh_size_factor
    if r.mesh_method != "stretched_solid":
        entry["mesh_method"] = r.mesh_method
    if r.sets_recovered:
        entry["sets_recovered"] = True
    return entry


def _point(
    t: float,
    r: PointResult,
    lc_id: str,
    load: float,
    allowable: Callable[[float], float],
    role: str,
    model: sg.Surrogate | None = None,
) -> DoEPoint:
    s = r.cases[lc_id].max_von_mises_MPa
    allow = allowable(t)
    outputs = {
        "max_von_mises_MPa": s,
        "max_displacement_mm": r.cases[lc_id].max_displacement_mm,
        "allowable_MPa": allow,
        "margin": allow / s,
        "load_kN": load,
    }
    if model is not None:
        p = model.predict([t], load)
        outputs |= {
            "predicted_MPa": float(p.stress[0]),
            "predicted_low_MPa": float(p.low[0]),
            "predicted_high_MPa": float(p.high[0]),
            "predicted_margin": allow / float(p.stress[0]),
        }
    return DoEPoint(
        inputs={"thickness": t},
        outputs=outputs,
        solver_run_id=r.cases[lc_id].solver_run_id,
        role=role,  # type: ignore[arg-type]
        model_version=r.model_version,
        seconds=r.seconds,
    )


def _block6_check(run: _Run, lc_id: str, model: sg.Surrogate) -> dict[str, Any] | None:
    """The surrogate at the run's own thickness against block 6's solve there (not a training point)."""
    b6 = next((r for r in run.runs.runs if r.load_case_id == lc_id), None)
    if b6 is None:
        return None
    pred = model.predict([run.nominal], b6.total_force_N / 1000.0)
    return {
        "solver_run_id": b6.solver_run_id,
        "block6_margin": b6.allowable_MPa / b6.max_von_mises_MPa,
        "surrogate_margin": run.allowable(run.nominal) / float(pred.stress[0]),
        "block6_inside_interval": bool(pred.low[0] <= b6.max_von_mises_MPa <= pred.high[0]),
    }


def _training_version(train: list[tuple[float, PointResult]], lc_id: str) -> str:
    """Hash of the training rows (plan Phase 5: surrogates registered "with training data versions")."""
    rows = [
        {
            "thickness": t,
            "max_von_mises_MPa": r.cases[lc_id].max_von_mises_MPa,
            "solver_run_id": r.cases[lc_id].solver_run_id,
            "model_version": r.model_version,
        }
        for t, r in train
    ]
    return "sha256:" + hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def _thickest_band(materials: packs.PackFile, grade: str) -> float:
    wanted = grade.strip().upper().replace(" ", "")
    for m in materials.data["materials"]:
        if m["grade"].upper() == wanted:
            return max(float(b["max_thickness_mm"]) for b in m["yield_by_thickness"])
    raise packs.PackError(f"material {grade!r} is not in the pack")


def _thickness_source(graph: DesignGraph) -> SourceLocator | None:
    for n in graph.nodes:
        if n.kind == "parameter" and n.attributes.get("role") == "thickness" and n.sources:
            return n.sources[0]
    return None


def _assumptions(
    ov: dict[str, float],
    recovered: bool,
    remeshed: bool = False,
    mesh_method: str = "per_thickness",
    stretched_fallback: bool = False,
) -> list[str]:
    if mesh_method == "one_mesh":
        meshing = [
            "each thickness is the block 5 solid's mesh at the run's thickness (block 6's mesh) stretched "
            "along z, checked to be a plate prismatic along z with through bores",
            "one mesh topology for every point (doe.json mesh_method one_mesh, OD-65): the fixed-bore peak "
            "is read on the same elements at every thickness; away from the run's thickness the element size "
            "through the thickness differs from block 6's size rule for that thickness (OD-57)",
        ]
    else:
        meshing = [
            "each thickness is the block 5 solid stretched along z, checked to be a plate prismatic along z "
            "with through bores",
            "each thickness is meshed with block 6's element-size rule for that thickness (OD-57), so mesh "
            "differences between points show as scatter that the surrogate's noise term absorbs",
        ]
    out = [
        *SOLVER_ASSUMPTIONS,
        "thickness is the only design variable; length, width, holes, material and load case are the run's",
        *meshing,
        "stress scales linearly with load (linear elastic), so the surrogate predicts stress per kN",
        "the allowable at each thickness is the material card's yield band for that thickness (EN 10025-2)",
        "DoE range, point counts, spot checks and sensitivity load range are starting values from the "
        "domain pack's doe.json, not plan values (OD-65)",
    ]
    if "thickness" in ov:
        out.append("the range is set from the run's override thickness, not the drawing's value (OD-63)")
    if recovered:
        out.append(
            "bore and top-face node sets were recovered from the mesh geometry, because block 6's mesher "
            "returns no sets for a stretched solid"
        )
    if remeshed:
        out.append(
            "a mesh with inverted elements was re-meshed with smaller elements than block 6's rule "
            "(block 6 mesh check; mesh_size_factor in the solve log, OD-57)"
        )
    if stretched_fallback:
        out.append(
            "a point whose stretched solid gave inverted elements at every re-mesh factor was meshed "
            "unstretched and the mesh stretched along z (mesh_method in the solve log, OD-65)"
        )
    return out


def _why(exc: BaseException) -> str:
    """An exception for a flag or log: its type and the end of its text (CalculiX puts the cause last)."""
    text = str(exc)
    return f"{type(exc).__name__}: {text if len(text) <= 300 else '...' + text[-300:]}"
