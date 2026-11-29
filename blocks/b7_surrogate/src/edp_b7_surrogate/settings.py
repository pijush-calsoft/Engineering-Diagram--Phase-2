"""Block 7 settings from the domain pack's ``doe.json``.

Every value in that file is a starting value, not a plan value (OD-65): the plan names the tools
(SciPy QMC, SALib, scikit-learn, MLflow; plan §4.2 block 7, Phase 5 Surrogate tasks) and the
targets (AC-P5-02, AC-P5-03), but not the range, point counts, split, spot checks or how the DoE
points are meshed (``solver.mesh_method``: ``per_thickness`` when the file does not say).
"""

from dataclasses import dataclass
from typing import Any

from edp_b6_solvers import packs
from edp_b7_surrogate.solve import MESH_METHODS


@dataclass(frozen=True)
class Settings:
    variable: str
    unit: str
    low_factor: float
    high_factor: float
    seed: int
    train_points: int
    holdout_points: int
    band_edge_spot_checks: bool
    curve_points: int
    load_low_factor: float
    load_high_factor: float
    sobol_base_samples: int
    max_parallel_solves: int
    mesh_method: str
    file: packs.PackFile

    @classmethod
    def from_pack(cls, pack: packs.PackFile) -> "Settings":
        d: dict[str, Any] = pack.data
        try:
            var, doe, sens = d["design_variable"], d["doe"], d["sensitivity"]
            s = cls(
                variable=str(var["name"]),
                unit=str(var["unit"]),
                low_factor=float(var["low_factor"]),
                high_factor=float(var["high_factor"]),
                seed=int(doe["seed"]),
                train_points=int(doe["train_points"]),
                holdout_points=int(doe["holdout_points"]),
                band_edge_spot_checks=bool(d["spot_checks"]["band_edges"]),
                curve_points=int(d["curve_points"]),
                load_low_factor=float(sens["load_low_factor"]),
                load_high_factor=float(sens["load_high_factor"]),
                sobol_base_samples=int(sens["base_samples"]),
                max_parallel_solves=int(d["solver"]["max_parallel_solves"]),
                mesh_method=str(d["solver"].get("mesh_method", "per_thickness")),
                file=pack,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise packs.PackError(f"{pack.path.name}: missing or invalid setting ({exc})") from exc
        if s.variable != "thickness":
            raise packs.PackError(f"{pack.path.name}: only the plate thickness can vary, not {s.variable!r}")
        if not 0 < s.low_factor < 1 < s.high_factor:
            raise packs.PackError(f"{pack.path.name}: need 0 < low_factor < 1 < high_factor")
        if s.train_points < 3 or s.holdout_points < 1:
            raise packs.PackError(f"{pack.path.name}: need at least 3 training and 1 hold-out point")
        if s.sobol_base_samples < 2 or s.sobol_base_samples & (s.sobol_base_samples - 1):
            raise packs.PackError(f"{pack.path.name}: sensitivity base_samples must be a power of two")
        if s.mesh_method not in MESH_METHODS:
            raise packs.PackError(f"{pack.path.name}: solver mesh_method must be one of {MESH_METHODS}")
        if s.max_parallel_solves < 1 or s.curve_points < 2:
            raise packs.PackError(f"{pack.path.name}: max_parallel_solves and curve_points must be positive")
        return s
