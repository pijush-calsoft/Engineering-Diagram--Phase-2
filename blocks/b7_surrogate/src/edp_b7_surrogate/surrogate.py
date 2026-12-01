"""DoE design, Gaussian-process surrogate, envelope and sensitivity (plan Phase 5 Surrogate tasks 1-4).

- DoE: SciPy QMC Latin hypercube on the thickness range (plan §4.2 block 7 names SciPy QMC).
- Surrogate: scikit-learn ``GaussianProcessRegressor`` (the plan's Gaussian-process family, OD-16;
  the deck prefers PINN or reduced-order models, plan-vs-deck D9). Target: the natural log of the
  peak von Mises stress per kN of load, against the log of the thickness. The model is linear elastic,
  so stress is proportional to load and the load enters exactly; a plate in bending has stress close
  to a power of the thickness, which is a straight line in log-log axes and easy for the GP.
- Interval: the GP predictive standard deviation in log space (white-noise term included, so a
  prediction interval rather than a band on the mean), combined in quadrature with the root mean square
  leave-one-out residual of the interior training points, then mapped back to stress. With six points
  the GP interpolates them and its noise term falls to its floor, which made the bare GP interval far
  too narrow on the demo plate (3 of 6 checks inside, 2026-11-27); the leave-one-out term measures the
  scatter the GP cannot see. Range-end points are left out of it, since leaving them out is an
  extrapolation the envelope never makes. A method choice, not a plan value (OD-65).
- Margin = allowable(t) / predicted stress(t) at the load case's load (deck slide 53: "margin is
  capacity over demand; 1.0 means failure"); the allowable follows the material card's yield band.
- Sensitivity: SALib Sobol indices (Saltelli sampling) of the predicted margin over thickness and load.
"""

import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.stats import norm, qmc  # type: ignore[import-untyped]  # scipy ships no type stubs

THRESHOLD = 1.0  # deck slide 53: "margin is capacity over demand; 1.0 means failure"
INTERVAL_LEVEL = 0.9  # AC-P5-03: "calibrated 90 % intervals" (plan Phase 5 exit criteria)
HOLDOUT_TARGET = 0.05  # AC-P5-02: "surrogate error on held-out DoE points <= 5 %" (plan Phase 5 exit)

METHOD = (
    "scikit-learn GaussianProcessRegressor (linear + RBF + white noise kernel, normalised target, "
    "log thickness input); interval widened by the leave-one-out scatter of the interior training points"
)
TARGET = "log max_von_mises_MPa per kN of load"
HOLDOUT_ERROR_DEFINITION = (
    "maximum over the hold-out points of |predicted - solved| / solved for the peak von Mises stress "
    "at the load case's load; predicted = exp of the GP mean of the log stress (TBD-AC-5 open)"
)


def design(
    low: float, high: float, n_train: int, n_holdout: int, seed: int
) -> tuple[list[float], list[float]]:
    """Training and hold-out thicknesses: one Latin hypercube over [low, high] (fixed seed). The hold-out
    points are interior points spread evenly through the sorted design, so the training points still
    span the range and the GP never extrapolates on a hold-out point. (A random choice of hold-out
    points left one training point below 20 mm on the demo plate, 2026-11-27.)"""
    n = n_train + n_holdout
    unit = qmc.LatinHypercube(d=1, rng=np.random.default_rng(seed)).random(n)[:, 0]
    ts = sorted(float(v) for v in qmc.scale(unit[:, None], [low], [high])[:, 0])
    hold_idx = {int(round(float(i))) for i in np.linspace(1, n - 2, n_holdout + 2)[1:-1]}
    if len(hold_idx) < n_holdout:  # rounding collided: take the remaining interior points in order
        hold_idx |= set([i for i in range(1, n - 1) if i not in hold_idx][: n_holdout - len(hold_idx)])
    train = [t for i, t in enumerate(ts) if i not in hold_idx]
    holdout = [t for i, t in enumerate(ts) if i in hold_idx]
    return train, holdout


@dataclass
class Prediction:
    stress: np.ndarray  # MPa at the given load (median of the predictive distribution)
    low: np.ndarray  # lower bound of the interval
    high: np.ndarray  # upper bound of the interval


class Surrogate:
    """GP on log(stress per kN) vs standardised log(thickness).

    Kernel: a linear term (``DotProduct``: the power law, a straight line in log-log axes) plus a
    smooth departure from it (``RBF``, length scale at least half the spread of the training inputs, so
    point-to-point scatter goes to the noise term rather than into wiggles) plus white noise (mesh
    scatter between points). Bounds and initial values are starting values, not plan values (OD-65).
    """

    def __init__(self, seed: int, level: float = INTERVAL_LEVEL) -> None:
        from sklearn.gaussian_process import GaussianProcessRegressor
        from sklearn.gaussian_process.kernels import RBF, ConstantKernel, DotProduct, WhiteKernel

        kernel = (
            ConstantKernel(1.0, (1e-3, 1e3)) * DotProduct(1.0, (1e-3, 1e3))
            + ConstantKernel(0.1, (1e-6, 1e2)) * RBF(1.0, (0.5, 1e2))
            + WhiteKernel(1e-4, (1e-10, 1e-1))
        )
        self.gp = GaussianProcessRegressor(
            kernel=kernel, normalize_y=True, n_restarts_optimizer=5, random_state=seed
        )
        self.level = level
        self.z = float(norm.ppf(0.5 + level / 2))
        self._centre, self._spread = 0.0, 1.0
        self.loo_rmse = 0.0

    def _x(self, thickness: Sequence[float] | np.ndarray) -> np.ndarray:
        return ((np.log(np.asarray(thickness, dtype=float)) - self._centre) / self._spread)[:, None]

    def fit(self, thickness: Sequence[float], stress_per_kn: Sequence[float]) -> "Surrogate":
        from sklearn.exceptions import ConvergenceWarning

        logs = np.log(np.asarray(thickness, dtype=float))
        self._centre, self._spread = float(logs.mean()), float(logs.std()) or 1.0
        y = np.log(np.asarray(stress_per_kn, dtype=float))
        x = self._x(thickness)
        with warnings.catch_warnings():
            # Hyperparameters at a bound are expected for near-exact power laws (noise at its floor).
            warnings.simplefilter("ignore", ConvergenceWarning)
            self.gp.fit(x, y)
            self.loo_rmse = self._interior_loo(x, y)
        return self

    def _interior_loo(self, x: np.ndarray, y: np.ndarray) -> float:
        """RMS leave-one-out residual (log stress) over the interior points, with the fitted kernel."""
        from sklearn.gaussian_process import GaussianProcessRegressor

        order = np.argsort(x[:, 0])
        residuals = []
        for i in order[1:-1]:
            keep = np.arange(len(y)) != i
            gp = GaussianProcessRegressor(kernel=self.gp.kernel_, optimizer=None, normalize_y=True)
            gp.fit(x[keep], y[keep])
            residuals.append(float(y[i] - gp.predict(x[i : i + 1])[0]))
        return float(np.sqrt(np.mean(np.square(residuals)))) if residuals else 0.0

    def predict(self, thickness: Sequence[float] | np.ndarray, load_kn: float) -> Prediction:
        mean, gp_std = self.gp.predict(self._x(thickness), return_std=True)
        std = np.sqrt(gp_std**2 + self.loo_rmse**2)
        return Prediction(
            stress=np.exp(mean) * load_kn,
            low=np.exp(mean - self.z * std) * load_kn,
            high=np.exp(mean + self.z * std) * load_kn,
        )

    @property
    def kernel(self) -> str:
        return str(self.gp.kernel_)

    @property
    def input_centre(self) -> float:
        """Mean of ln(thickness) over the training points (the GP input is centred on it)."""
        return self._centre

    @property
    def input_spread(self) -> float:
        """Standard deviation of ln(thickness) over the training points (the GP input is scaled by it)."""
        return self._spread


def holdout_error(
    model: Surrogate, thickness: Sequence[float], stress: Sequence[float], load_kn: float
) -> float:
    pred = model.predict(thickness, load_kn).stress
    solved = np.asarray(stress, dtype=float)
    return float(np.max(np.abs(pred - solved) / solved))


def inside_interval(
    model: Surrogate, thickness: Sequence[float], stress: Sequence[float], load_kn: float
) -> list[bool]:
    p = model.predict(thickness, load_kn)
    return [bool(lo <= s <= hi) for s, lo, hi in zip(stress, p.low, p.high, strict=True)]


@dataclass
class Curve:
    thickness: np.ndarray
    margin: np.ndarray
    margin_low: np.ndarray  # allowable / upper stress bound
    margin_high: np.ndarray  # allowable / lower stress bound
    capacity: np.ndarray  # load (kN) at margin 1
    capacity_low: np.ndarray
    capacity_high: np.ndarray


def margin_curve(
    model: Surrogate, thickness: np.ndarray, allowable: Callable[[float], float], load_kn: float
) -> Curve:
    p = model.predict(thickness, load_kn)
    allow = np.array([allowable(float(t)) for t in thickness])
    return Curve(
        thickness=thickness,
        margin=allow / p.stress,
        margin_low=allow / p.high,
        margin_high=allow / p.low,
        capacity=allow / p.stress * load_kn,
        capacity_low=allow / p.high * load_kn,
        capacity_high=allow / p.low * load_kn,
    )


def crossings(ts: np.ndarray, values: np.ndarray, threshold: float = THRESHOLD) -> list[float]:
    """Where ``values`` crosses ``threshold`` along ``ts`` (linear interpolation between grid points)."""
    out: list[float] = []
    d = values - threshold
    for i in range(len(ts) - 1):
        a, b = d[i], d[i + 1]
        if a == 0:
            out.append(float(ts[i]))
        elif a * b < 0:
            out.append(float(ts[i] + (ts[i + 1] - ts[i]) * a / (a - b)))
    if len(d) and d[-1] == 0:
        out.append(float(ts[-1]))
    return out


@dataclass
class BoundaryResult:
    value: float | None
    value_low: float | None
    value_high: float | None
    note: str


def nearest(values: list[float], target: float) -> float | None:
    return min(values, key=lambda v: abs(v - target)) if values else None


def find_boundary(curve: Curve, threshold: float = THRESHOLD) -> BoundaryResult:
    """Where the predicted margin first crosses the threshold, with the crossings of the band edges.

    The optimistic edge (``margin_high``) crosses at a thinner plate than the pessimistic edge
    (``margin_low``); ``value_low``/``value_high`` are the smaller and larger of the two. When only
    one edge crosses inside the range, its crossing goes to the side it belongs to: the optimistic
    edge to ``value_low``, the pessimistic edge to ``value_high``, and the other stays None.
    """
    ts = curve.thickness
    mid = crossings(ts, curve.margin, threshold)
    if not mid:
        side = "above" if curve.margin[0] > threshold else "below"
        return BoundaryResult(
            None,
            None,
            None,
            f"the predicted margin stays {side} the threshold over the whole range studied: no crossing",
        )
    value = mid[0]
    optimistic = nearest(crossings(ts, curve.margin_high, threshold), value)
    pessimistic = nearest(crossings(ts, curve.margin_low, threshold), value)
    edges = [e for e in (optimistic, pessimistic) if e is not None]
    value_low: float | None
    value_high: float | None
    if len(edges) == 2:
        value_low, value_high = min(edges), max(edges)
    else:  # a lone crossing keeps its own side (review 2026-11-27: it went to value_low either way)
        value_low, value_high = optimistic, pessimistic
    notes = []
    if len(mid) > 1:
        notes.append(
            f"the predicted margin crosses {threshold:g} {len(mid)} times; the first crossing is given"
        )
    if len(edges) < 2:
        notes.append("a band edge does not cross the threshold inside the range")
    return BoundaryResult(value, value_low, value_high, "; ".join(notes))


def sobol(
    model: Surrogate,
    allowable: Callable[[float], float],
    t_range: tuple[float, float],
    load_range: tuple[float, float],
    base_samples: int,
    seed: int,
) -> tuple[dict[str, float], dict[str, float], int]:
    """Sobol S1 and ST of the predicted margin over thickness and load (SALib, Saltelli sampling)."""
    from SALib.analyze import sobol as sobol_analyze
    from SALib.sample import sobol as sobol_sample

    names = ["thickness", "load"]
    problem: dict[str, Any] = {"num_vars": 2, "names": names, "bounds": [list(t_range), list(load_range)]}
    x = sobol_sample.sample(problem, base_samples, calc_second_order=False, seed=seed)
    per_kn = model.predict(x[:, 0], 1.0).stress
    allow = np.array([allowable(float(t)) for t in x[:, 0]])
    y = allow / (per_kn * x[:, 1])
    res = sobol_analyze.analyze(problem, y, calc_second_order=False, seed=seed)
    s1 = {n: float(v) for n, v in zip(names, res["S1"], strict=True)}
    st = {n: float(v) for n, v in zip(names, res["ST"], strict=True)}
    return s1, st, int(len(y))
