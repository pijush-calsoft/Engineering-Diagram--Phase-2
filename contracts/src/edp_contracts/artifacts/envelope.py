"""``envelope`` artifact, schema v0.1 (added 2026-11-27, additive: contract stays v0.1).

Block 7's output (plan §2.1 B7 to O3, Phase 5 Surrogate tasks 1 to 4): DoE batches run through
a solver connector, a surrogate fitted to them with its hold-out error (AC-P5-02) and interval
calibration (AC-P5-03), a sensitivity analysis, and the failure envelope with an uncertainty
band, checked by solver spot-checks near the boundary.

The surrogate method is open (OD-16: Gaussian process family in the plan, PINN or reduced-order
models in the deck); the record names the method it used. Block 8 reads every number it reports
about the envelope from here (plan Phase 6 Insight task 2).
"""

from typing import Literal

from pydantic import BaseModel

from edp_contracts.block import SourceLocator

SCHEMA_VERSION = "0.1.0"


class DesignVariable(BaseModel):
    name: str  # e.g. "thickness"
    unit: str  # e.g. "mm"
    low: float
    high: float
    nominal: float  # the value the run used (drawing value or override)
    source: SourceLocator | None = None  # where the nominal came from (drawing dimension)


class DoEPoint(BaseModel):
    inputs: dict[str, float]  # design variable -> value
    outputs: dict[str, float]  # e.g. {"max_von_mises_MPa": ..., "allowable_MPa": ..., "margin": ...}
    solver_run_id: str
    role: Literal["train", "holdout", "spot_check"]
    model_version: str  # the geometry the solver ran (STEP hash and scaling)
    seconds: float | None = None


class SurrogateFit(BaseModel):
    method: str  # e.g. "scikit-learn GaussianProcessRegressor (Matern 2.5 + white)"
    target: str  # the predicted output, e.g. "log max_von_mises_MPa per kN"
    train_points: int
    holdout_points: int
    holdout_error: float | None = None  # max relative error on hold-out points (AC-P5-02)
    holdout_error_definition: str = ""  # how the error is measured (TBD-AC-5)
    interval_level: float = 0.9  # nominal level of the prediction interval (AC-P5-03)
    interval_coverage: float | None = None  # observed coverage on hold-out and spot-check points
    registry_uri: str | None = None  # where the fitted model is registered (MLflow run)
    training_data_version: str  # hash of the DoE training rows


class Sensitivity(BaseModel):
    method: str  # e.g. "SALib Sobol (Saltelli sampling) on the surrogate"
    output: str
    first_order: dict[str, float]  # variable -> S1
    total_order: dict[str, float]  # variable -> ST
    samples: int


class EnvelopePoint(BaseModel):
    inputs: dict[str, float]  # e.g. {"thickness": 12.0}
    predicted_margin: float
    margin_low: float  # lower bound of the prediction interval
    margin_high: float  # upper bound of the prediction interval
    capacity: dict[str, float] = {}  # e.g. {"axial_tension_kN": ...} load at margin 1, with bounds


class Boundary(BaseModel):
    """Where the predicted margin crosses the requirement threshold, along one design variable."""

    variable: str
    threshold: float  # requirement threshold on the margin (1.0: capacity equals demand)
    value: float | None = None  # predicted crossing, None if not crossed in the range
    value_low: float | None = None  # crossing of the interval bounds (uncertainty band)
    value_high: float | None = None
    note: str = ""


class Envelope(BaseModel):
    """One failure envelope per load case."""

    load_case_id: str
    load_case_row: SourceLocator
    illustrative_load: bool = False
    quantity: str = "stress"
    variables: list[DesignVariable] = []
    doe_method: str = ""  # e.g. "SciPy QMC Latin hypercube, 1 variable"
    points: list[DoEPoint] = []
    surrogate: SurrogateFit | None = None
    sensitivity: Sensitivity | None = None
    curve: list[EnvelopePoint] = []  # predicted margin with its band across the range
    boundaries: list[Boundary] = []
    assumptions: list[str] = []


class Envelopes(BaseModel):
    schema_version: str = SCHEMA_VERSION
    envelopes: list[Envelope] = []
