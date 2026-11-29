"""Mesh convergence study for block 6 (OD-57; plan §7 Solvers tracks mesh convergence with no target;
acceptance-criteria.md §6 "Tracked with no target in the plan: mesh convergence"; plan Phase 5:
"Meshes with quality checks (optional convergence study)").

The study runs block 6's own pipeline (``calculix.mesh_step``, ``SolverConnectors._uplift``,
``calculix.write_inp``, CalculiX, the domain-pack material card and load case) at several scalings
of block 6's size rule (``mesh_sizes``: both the maximum and the minimum element size are multiplied
by the same factor). Every level meshes with block 6's Gmsh high-order optimiser setting
(``mesh_check.HIGH_ORDER_OPTIMIZE``), so factor 1.0 is the first mesh block 6 makes. The study does
not re-mesh an inverted level as block 6 does; it flags ``MESH_QUALITY`` instead. For each level it
reports elements, nodes, the peak von Mises stress and where it is, the peak displacement, two
stress measures that avoid the fixed bores, and the meshing and solve times. Between levels it
reports relative changes; with three or more levels, the observed order, the Richardson
extrapolation and the grid convergence index (GCI) of the three finest levels.

**Fixed-bore singularity.** Block 6 fixes every node on the anchor bores (OD-56 modelling). Where
a fully fixed surface meets a free surface, linear elasticity has a stress singularity: the stress
grows without limit as the elements there shrink, so the peak at a fixed bore edge does not
converge, and its value says more about the mesh than about the plate. The study detects this
(peak element touching a fixed node and rising at every refinement, or diverging) and reports it
as ``FIXED_BORE_SINGULARITY``; it does not hide or smooth the peak.

**Stress away from the bores.** Two measures that do not sit on the singular edge:

- ``away_peak``: the peak von Mises stress over elements whose centroid lies farther than ``d``
  from the nearest fixed bore surface, for ``d`` = 1 and 2 plate thicknesses. Reason: by Saint-Venant's
  principle a local disturbance (here the singular field at the clamped edge) decays over a distance
  of the order of the section depth, which for a plate in bending is its thickness. The distances are
  starting values, not plan values (OD-57). The bore surfaces are found from the mesh (a circle fitted
  to each cluster of fixed nodes), so the measure works on any STEP, not only block 4's template.
- ``footprint_mean``: the volume-weighted mean von Mises stress of the elements whose centroid lies
  inside the column footprint (where the load is applied). An average converges where a peak may
  not; it is a check on the global solution, not a design stress.

Starting values (not plan values; recorded in OD-57): the refinement factors ``DEFAULT_FACTORS``
and the exclusion distances ``EXCLUSION_THICKNESSES``. The safety factor 1.25 and the GCI formulas
are from the published method (Roache's GCI for three or more grids, in the form of Celik et al.,
"Procedure for estimation and reporting of uncertainty due to discretization in CFD applications",
J. Fluids Eng. 130 (2008) 078001), not from the plan.

Usage (on a STEP and its design graph JSON):
``uv run python -m edp_b6_solvers.convergence --step M.step --graph G.json --pack construction``
"""

import argparse
import hashlib
import json
import math
import subprocess
import tempfile
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from edp_b6_solvers import calculix, mesh_check, packs
from edp_b6_solvers.block import (
    ASSUMPTIONS,
    FAMILY_BY_PACK,
    SolverConnectors,
    _hole_diameters,
    _outline,
    mesh_sizes,
    timeout_s,
)
from edp_contracts import SourceLocator
from edp_contracts.artifacts.design_graph import DesignGraph

STUDY_VERSION = "0.1.0"
# Starting values, not plan values (OD-57): coarser by sqrt(2), block 6's rule, finer by 1/sqrt(2) in
# size. The recorded suite run adds 0.5 with ``--factors 1.41 1 0.71 0.5``.
DEFAULT_FACTORS: tuple[float, ...] = (1.41, 1.0, 0.71)
# Starting values, not plan values (OD-57): exclusion distance from a fixed bore, in plate thicknesses.
EXCLUSION_THICKNESSES: tuple[float, ...] = (1.0, 2.0)
GCI_SAFETY_FACTOR = 1.25  # Roache, three or more grids (Celik et al. 2008); method constant, not plan
# Celik et al. 2008 recommend a refinement ratio above 1.3 between levels; method value, not plan.
MIN_REFINEMENT_RATIO = 1.3
# Starting value, not a plan value (OD-57): level-to-level changes below this share of the value are
# treated as numerical noise when reading the convergence type.
NOISE_RELATIVE = 0.01
SINGULARITY_CODE = "FIXED_BORE_SINGULARITY"


class StudyError(ValueError):
    """The inputs do not allow a study (no material, no load case, no thickness)."""


# --------------------------------------------------------------------------------------------
# Convergence maths (pure functions; unit-tested with synthetic numbers)
# --------------------------------------------------------------------------------------------


def representative_size(volume_mm3: float, elements: int) -> float:
    """Representative element size h = (V / N)^(1/3) (Celik et al. 2008, eq. 1)."""
    if elements <= 0 or volume_mm3 <= 0:
        raise ValueError("volume and element count must be positive")
    return float((volume_mm3 / elements) ** (1.0 / 3.0))


def relative_changes(values: Sequence[float]) -> list[float | None]:
    """(v[i+1] - v[i]) / v[i] for each step from one level to the next (coarse to fine)."""
    out: list[float | None] = []
    for a, b in zip(values, values[1:], strict=False):
        out.append(None if a == 0 else (b - a) / abs(a))
    return out


def classify(phi_fine: float, phi_mid: float, phi_coarse: float) -> tuple[str, float | None]:
    """Convergence type from the ratio R = eps21 / eps32 (1 = finest), with the ratio.

    0 < R < 1 monotonic convergence; -1 < R < 0 oscillatory convergence; R <= -1 oscillatory
    divergence; R >= 1 monotonic divergence (a singular quantity grows like h^-a and gives R > 1).
    """
    e21, e32 = phi_mid - phi_fine, phi_coarse - phi_mid
    if e21 == 0 and e32 == 0:
        return "unchanged", None
    if e32 == 0:
        return "monotonic divergence", None
    ratio = e21 / e32
    if 0 <= ratio < 1:
        return "monotonic convergence", ratio
    if -1 < ratio < 0:
        return "oscillatory convergence", ratio
    if ratio <= -1:
        return "oscillatory divergence", ratio
    return "monotonic divergence", ratio


def observed_order(
    phi: tuple[float, float, float], h: tuple[float, float, float], iterations: int = 100, tol: float = 1e-10
) -> float | None:
    """Observed order p from three levels, finest first (Celik et al. 2008, eqs. 3a-3c).

    Works for a non-constant refinement ratio by fixed-point iteration on
    p = |ln|eps32 / eps21| + q(p)| / ln r21, q(p) = ln((r21^p - s) / (r32^p - s)).
    None when the differences vanish or the iteration does not settle.
    """
    (p1, p2, p3), (h1, h2, h3) = phi, h
    e21, e32 = p2 - p1, p3 - p2
    if e21 == 0 or e32 == 0 or not (h1 < h2 < h3):
        return None
    r21, r32 = h2 / h1, h3 / h2
    s = 1.0 if e32 / e21 > 0 else -1.0
    base = math.log(abs(e32 / e21))
    p = abs(base) / math.log(r21)
    for _ in range(iterations):
        try:
            q = math.log((r21**p - s) / (r32**p - s))
        except (ValueError, ZeroDivisionError, OverflowError):
            return None
        nxt = abs(base + q) / math.log(r21)
        if abs(nxt - p) < tol:
            return nxt
        p = nxt
    return None


def richardson(phi: tuple[float, float, float], h: tuple[float, float, float]) -> dict[str, Any]:
    """Classification, observed order, Richardson extrapolation and GCI of the finest level.

    ``phi`` and ``h`` are finest first. Extrapolation and GCI are given only for monotonic
    convergence: elsewhere they have no meaning and are left out with the reason.
    """
    kind, ratio = classify(*phi)
    out: dict[str, Any] = {
        "levels_used": 3,
        "convergence": kind,
        "ratio_R": ratio,
        "observed_order": None,
        "extrapolated": None,
        "approx_relative_error_fine": None,
        "extrapolated_relative_error_fine": None,
        "gci_fine": None,
        "refinement_ratios": [h[1] / h[0], h[2] / h[1]],
        "note": "",
        "warnings": [],
    }
    (p1, p2, _), (h1, h2, _) = phi, h
    out["approx_relative_error_fine"] = abs((p1 - p2) / p1) if p1 else None
    if min(out["refinement_ratios"]) < MIN_REFINEMENT_RATIO:
        out["warnings"].append(
            f"refinement ratio {min(out['refinement_ratios']):.2f} is below {MIN_REFINEMENT_RATIO} "
            "(Celik et al. 2008): the observed order and GCI are unreliable"
        )
    p3 = phi[2]
    if p1 and p3 and max(abs(p1 - p2) / abs(p1), abs(p2 - p3) / abs(p2 or p1)) < NOISE_RELATIVE:
        out["warnings"].append(
            f"both changes are below {100 * NOISE_RELATIVE:g} % (starting value, OD-57): the convergence "
            "type is within numerical noise"
        )
    if kind == "unchanged":
        out.update(extrapolated=p1, gci_fine=0.0, note="no change between the three levels")
        return out
    if kind != "monotonic convergence":
        out["note"] = f"{kind}: no observed order, extrapolation or GCI"
        return out
    p = observed_order(phi, h)
    if p is None or p <= 0:
        out["note"] = "observed order could not be found"
        return out
    rp = (h2 / h1) ** p
    ext = (rp * p1 - p2) / (rp - 1)
    out["observed_order"] = p
    out["extrapolated"] = ext
    out["extrapolated_relative_error_fine"] = abs((ext - p1) / ext) if ext else None
    if out["approx_relative_error_fine"] is not None:
        out["gci_fine"] = GCI_SAFETY_FACTOR * out["approx_relative_error_fine"] / (rp - 1)
    return out


def assess(values: Sequence[float], h: Sequence[float]) -> dict[str, Any]:
    """Relative changes over all levels (coarse to fine) and, with three or more, the three-level
    Richardson analysis of the three finest levels."""
    order = sorted(range(len(values)), key=lambda i: -h[i])  # coarse to fine
    vals = [values[i] for i in order]
    hs = [h[i] for i in order]
    out: dict[str, Any] = {
        "values_coarse_to_fine": vals,
        "h_coarse_to_fine_mm": hs,
        "relative_changes": relative_changes(vals),
        "monotonic_increase": all(b > a for a, b in zip(vals, vals[1:], strict=False)) and len(vals) > 1,
    }
    if len(vals) >= 3:
        out["richardson"] = richardson((vals[-1], vals[-2], vals[-3]), (hs[-1], hs[-2], hs[-3]))
    else:
        out["richardson"] = None
    return out


def singularity_verdict(peak: dict[str, Any], peak_at_fixed: Sequence[bool]) -> dict[str, Any]:
    """Is the peak von Mises stress a fixed-bore singularity? Starting rule, not a plan rule (OD-57).

    - ``singular``: the peak sits in an element touching a fixed node at every level, rises at every
      refinement, and three levels diverge monotonically (R >= 1: the growth does not slow down, as
      for a stress that grows like h^-a).
    - ``suspected``: the peak sits at a fixed bore at every level, and either rises at every
      refinement or does not converge over three levels (monotonic or oscillatory divergence).
    - ``not_detected``: otherwise. A converging peak at a fixed bore is still reported as such.
    """
    at_bore = bool(peak_at_fixed) and all(peak_at_fixed)
    rising = bool(peak.get("monotonic_increase"))
    rich = peak.get("richardson") or {}
    kind = rich.get("convergence")
    diverging = kind in ("monotonic divergence", "oscillatory divergence")
    if at_bore and rising and kind == "monotonic divergence":
        status = "singular"
    elif at_bore and (rising or diverging):
        status = "suspected"
    else:
        status = "not_detected"
    reason = (
        f"peak at a fixed bore at every level: {at_bore}; rises at every refinement: {rising}; "
        f"three-level convergence: {kind or 'not assessed (fewer than three levels)'}"
    )
    return {"status": status, "peak_at_fixed_bore": list(peak_at_fixed), "reason": reason}


# --------------------------------------------------------------------------------------------
# Geometry helpers
# --------------------------------------------------------------------------------------------


@dataclass
class Bore:
    cx: float
    cy: float
    radius: float
    rms_mm: float
    nodes: int


def fit_circle(xy: np.ndarray) -> tuple[float, float, float, float]:
    """Least-squares circle through points (algebraic fit): centre, radius, rms radial residual."""
    x, y = xy[:, 0], xy[:, 1]
    a = np.column_stack([x, y, np.ones_like(x)])
    b = -(x * x + y * y)
    (d, e, f), *_ = np.linalg.lstsq(a, b, rcond=None)
    cx, cy = -d / 2, -e / 2
    r = math.sqrt(max(cx * cx + cy * cy - f, 0.0))
    rms = float(np.sqrt(np.mean((np.hypot(x - cx, y - cy) - r) ** 2)))
    return float(cx), float(cy), r, rms


def cluster_points(xy: np.ndarray, link_mm: float) -> np.ndarray:
    """Label points so that points closer than ``link_mm`` (directly or through a chain) share a label."""
    labels = np.full(len(xy), -1, dtype=np.int64)
    current = 0
    for seed in range(len(xy)):
        if labels[seed] >= 0:
            continue
        labels[seed] = current
        frontier = [seed]
        while frontier:
            i = frontier.pop()
            near = np.flatnonzero((labels < 0) & (np.hypot(*(xy - xy[i]).T) <= link_mm))
            labels[near] = current
            frontier.extend(int(j) for j in near)
        current += 1
    return labels


def find_bores(mesh: calculix.Mesh, fixed: Sequence[int], link_mm: float) -> list[Bore]:
    """Group the fixed nodes into bores (nodes closer than ``link_mm`` in plan are one bore) and
    fit a circle to each in the xy plane (the bores run through the plate along z)."""
    if not fixed:
        return []
    xy = np.array([mesh.nodes[n][:2] for n in fixed], dtype=float)
    labels = cluster_points(xy, link_mm)
    bores = []
    for k in range(int(labels.max()) + 1):
        pts = xy[labels == k]
        if len(pts) < 3:
            continue
        cx, cy, r, rms = fit_circle(pts)
        bores.append(Bore(cx, cy, r, rms, len(pts)))
    return sorted(bores, key=lambda b: (round(b.cx, 3), round(b.cy, 3)))


@dataclass
class ElementTable:
    ids: np.ndarray
    centroids: np.ndarray
    volumes: np.ndarray
    touches_fixed: np.ndarray


def element_table(mesh: calculix.Mesh, fixed: Sequence[int]) -> ElementTable:
    nodes = mesh.nodes
    ids = np.array([e[0] for e in mesh.elements], dtype=np.int64)
    corners = np.array([[nodes[n] for n in e[1:5]] for e in mesh.elements], dtype=float)  # (N, 4, 3)
    centroids = corners.mean(axis=1)
    a, b, c, d = (corners[:, i, :] for i in range(4))
    volumes = np.abs(np.einsum("ij,ij->i", b - a, np.cross(c - a, d - a))) / 6.0
    fixed_set = set(fixed)
    touches = np.array([any(n in fixed_set for n in e[1:]) for e in mesh.elements], dtype=bool)
    return ElementTable(ids, centroids, volumes, touches)


def distance_to_bores(points: np.ndarray, bores: Sequence[Bore]) -> np.ndarray:
    """Plan distance from each point to the nearest bore surface (inf when there is no bore)."""
    if not bores:
        return np.full(len(points), np.inf)
    d = [np.hypot(points[:, 0] - b.cx, points[:, 1] - b.cy) - b.radius for b in bores]
    return np.min(np.vstack(d), axis=0)


# --------------------------------------------------------------------------------------------
# Solver run with the full stress field
# --------------------------------------------------------------------------------------------


solver_failure = calculix.solver_failure  # moved to the connector; kept here for existing callers


def solve_fields(
    deck: str, timeout: float, threads: int | None = None
) -> tuple[dict[int, float], dict[int, float], str | None]:
    """Run CalculiX and return per-node displacement, per-element peak von Mises and the version.

    Same process as ``calculix.run_ccx`` (separate GPL process, plan §9), but keeps the whole
    per-element field, which the study needs and ``run_ccx`` reduces to its maximum.
    """
    ccx = calculix.ccx_path()
    if ccx is None:
        raise calculix.SolverUnavailableError("CalculiX not found: set EDP_CCX to the ccx executable")
    env = calculix._ccx_env(ccx)
    if threads:
        env["OMP_NUM_THREADS"] = str(threads)
        env["CCX_NPROC_EQUATION_SOLVER"] = str(threads)
    with tempfile.TemporaryDirectory(prefix="edp-conv-") as tmp:
        work = Path(tmp)
        (work / "job.inp").write_text(deck, encoding="utf-8")
        proc = subprocess.run(
            [str(ccx), "-i", "job"],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        dat = work / "job.dat"
        if proc.returncode != 0 or not dat.exists():
            raise RuntimeError(solver_failure(proc.returncode, proc.stdout + proc.stderr))
        disp, stress = calculix.parse_dat(dat.read_text(encoding="utf-8", errors="replace"))
    version = next(
        (ln.split("Version", 1)[1].strip() for ln in proc.stdout.splitlines() if "This is Version" in ln),
        None,
    )
    if not stress or not disp:
        raise RuntimeError("CalculiX wrote no stresses or displacements")
    return disp, stress, version


# --------------------------------------------------------------------------------------------
# Study
# --------------------------------------------------------------------------------------------


@dataclass
class Setup:
    """What block 6 would use for this STEP and design graph (same selection as ``SolverConnectors.run``)."""

    pack: str
    outline: dict[str, float]
    holes: list[float]
    card: packs.MaterialCard
    load_case: dict[str, Any]
    load_case_row: SourceLocator
    materials_sha256: str
    load_cases_sha256: str
    overrides: dict[str, float] = field(default_factory=dict)


def prepare(
    graph: DesignGraph,
    pack: str = "construction",
    overrides: dict[str, float] | None = None,
    load_case_id: str | None = None,
) -> Setup:
    materials = packs.load(pack, "materials.json")
    cases = packs.load(pack, "load_cases.json")
    outline = _outline(graph)
    outline.update(overrides or {})
    grade = next((str(n.attributes.get("name")) for n in graph.nodes if n.kind == "material"), None)
    if grade is None or "thickness" not in outline:
        raise StudyError("design graph needs a material and the plate thickness")
    card = packs.material(materials, grade, outline["thickness"])
    family = FAMILY_BY_PACK.get(pack)
    selected = [
        lc
        for lc in cases.data["load_cases"]
        if family in lc.get("applies_to", [])
        and lc.get("kind") == "base_plate_uplift"
        and (load_case_id is None or lc["id"] == load_case_id)
    ]
    if not selected:
        raise StudyError(f"no base_plate_uplift load case in pack {pack!r} for {family}")
    lc = selected[0]
    return Setup(
        pack=pack,
        outline=outline,
        holes=_hole_diameters(graph),
        card=card,
        load_case=lc,
        load_case_row=cases.locator(lc["id"]),
        materials_sha256=materials.sha256,
        load_cases_sha256=cases.sha256,
        overrides=dict(overrides or {}),
    )


def _level(
    step_file: Path,
    step_sha: str,
    model_version: str,
    setup: Setup,
    factor: float,
    exclusions_mm: Sequence[float],
    timeout: float,
    threads: int | None,
) -> dict[str, Any]:
    base_max, base_min = mesh_sizes(setup.outline["thickness"], setup.holes)
    size_max, size_min = base_max * factor, base_min * factor
    t0 = time.perf_counter()
    mesh = calculix.mesh_step(
        step_file, size_max, size_min, timeout, high_order_optimize=mesh_check.HIGH_ORDER_OPTIMIZE
    )
    mesh_s = time.perf_counter() - t0
    fixed, loads, loaded = SolverConnectors._uplift(mesh, setup.outline, setup.load_case)
    if not fixed or not loaded:
        raise StudyError("no bore or footprint nodes found")
    deck = calculix.write_inp(mesh, setup.card.E, setup.card.nu, fixed, loads)
    t1 = time.perf_counter()
    disp, stress, version = solve_fields(deck, timeout, threads)
    solve_s = time.perf_counter() - t1

    table = element_table(mesh, fixed)
    vm = np.array([stress.get(int(e), 0.0) for e in table.ids], dtype=float)
    bores = find_bores(mesh, fixed, link_mm=1.5 * size_max)
    dist = distance_to_bores(table.centroids, bores)
    volume = float(table.volumes.sum())

    def located(i: int, what: str) -> dict[str, Any]:
        x, y, z = (float(v) for v in table.centroids[i])
        loc = SourceLocator(
            file_id=step_sha,
            version=model_version,
            handle=f"element {int(table.ids[i])} ({what}, mesh factor {factor:g})",
            bbox=(x, y, x, y),
            confidence=1.0,
        )
        return {
            "value_MPa": float(vm[i]),
            "element": int(table.ids[i]),
            "centroid_mm": [x, y, z],
            "distance_to_fixed_bore_mm": float(dist[i]),
            "touches_fixed_node": bool(table.touches_fixed[i]),
            "location": loc.model_dump(mode="json"),
        }

    i_peak = int(np.argmax(vm))
    away = []
    for d in exclusions_mm:
        mask = dist > d
        if mask.any():
            i = int(np.flatnonzero(mask)[np.argmax(vm[mask])])
            item = located(i, f"peak beyond {d:g} mm of a fixed bore")
            # The away-peak sits on the zone boundary when it is within one element of it: then it
            # is still the bore's field decaying, and the measure depends on d.
            item["at_zone_edge"] = bool(dist[i] - d < size_max)
            away.append({"exclusion_mm": d, "elements": int(mask.sum()), **item})
        else:
            away.append({"exclusion_mm": d, "elements": 0, "value_MPa": None})

    bx, by = (float(v) for v in setup.load_case["column_footprint_mm"])
    cx, cy = setup.outline.get("length", 0.0) / 2, setup.outline.get("width", 0.0) / 2
    foot = (np.abs(table.centroids[:, 0] - cx) <= bx / 2) & (np.abs(table.centroids[:, 1] - cy) <= by / 2)
    foot_mean = float(np.average(vm[foot], weights=table.volumes[foot])) if foot.any() else None
    n_max = max(disp, key=lambda n: disp[n])
    return {
        "factor": factor,
        "size_max_mm": size_max,
        "size_min_mm": size_min,
        "high_order_optimize": mesh_check.HIGH_ORDER_OPTIMIZE,
        "elements": int(mesh.quality["elements"]),
        "nodes": len(mesh.nodes),
        "volume_mm3": volume,
        "h_mm": representative_size(volume, len(table.ids)),
        "min_scaled_jacobian": mesh.quality.get("min_scaled_jacobian"),
        "mean_scaled_jacobian": mesh.quality.get("mean_scaled_jacobian"),
        "fixed_nodes": len(fixed),
        "loaded_nodes": loaded,
        "bores": [asdict(b) for b in bores],
        "peak_von_mises": located(i_peak, "peak von Mises"),
        "max_displacement_mm": float(disp[n_max]),
        "max_displacement_node": int(n_max),
        "away_peak": away,
        "footprint_mean_MPa": foot_mean,
        "footprint_elements": int(foot.sum()),
        "mesh_seconds": round(mesh_s, 2),
        "solve_seconds": round(solve_s, 2),
        "solver_version": version,
    }


def run_study(
    step_bytes: bytes,
    graph: DesignGraph,
    pack: str = "construction",
    factors: Sequence[float] = DEFAULT_FACTORS,
    overrides: dict[str, float] | None = None,
    exclusion_thicknesses: Sequence[float] = EXCLUSION_THICKNESSES,
    step_uri: str = "step",
    load_case_id: str | None = None,
    timeout: float | None = None,
    threads: int | None = None,
    budget_s: float | None = None,
) -> dict[str, Any]:
    """Run block 6's pipeline at each factor of its size rule and report convergence.

    Levels run from coarse to fine; when ``budget_s`` is spent, finer levels are skipped and listed.
    A level whose meshing or solve fails (memory, time) is listed in ``failed_levels`` with the error
    and flagged ``LEVEL_FAILED``; finer levels are then skipped and the coarser ones are still reported.
    """
    started = time.perf_counter()
    setup = prepare(graph, pack, overrides, load_case_id)
    step_sha = hashlib.sha256(step_bytes).hexdigest()
    model_version = f"{step_uri}#sha256={step_sha[:16]}"
    t = setup.outline["thickness"]
    exclusions_mm = [k * t for k in exclusion_thicknesses]
    timeout = timeout or timeout_s()
    levels: list[dict[str, Any]] = []
    skipped: list[float] = []
    failed: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="edp-conv-step-") as tmp:
        step_file = Path(tmp) / "model.step"
        step_file.write_bytes(step_bytes)
        for f in sorted(factors, reverse=True):
            if failed or (budget_s is not None and time.perf_counter() - started > budget_s):
                skipped.append(f)  # after a failure, finer levels are larger still: not tried
                continue
            t_level = time.perf_counter()
            try:
                levels.append(
                    _level(step_file, step_sha, model_version, setup, f, exclusions_mm, timeout, threads)
                )
            except (RuntimeError, subprocess.TimeoutExpired, MemoryError) as exc:
                if isinstance(exc, calculix.SolverUnavailableError):
                    raise
                # A fine level can exceed the machine (memory, time); the coarser levels still stand.
                failed.append(
                    {
                        "factor": f,
                        "error": f"{type(exc).__name__}: {str(exc)[:1200]}",
                        "seconds": round(time.perf_counter() - t_level, 1),
                    }
                )
    if not levels:
        raise RuntimeError(f"no mesh level could be solved: {failed}")

    h = [lv["h_mm"] for lv in levels]
    quantities: dict[str, Any] = {
        "peak_von_mises_MPa": assess([lv["peak_von_mises"]["value_MPa"] for lv in levels], h),
        "max_displacement_mm": assess([lv["max_displacement_mm"] for lv in levels], h),
    }
    for k, d in enumerate(exclusions_mm):
        vals = [lv["away_peak"][k]["value_MPa"] for lv in levels]
        if levels and all(v is not None for v in vals):
            q = assess(vals, h)
            q["exclusion_mm"] = d
            q["at_zone_edge"] = [lv["away_peak"][k]["at_zone_edge"] for lv in levels]
            quantities[f"away_peak_{exclusion_thicknesses[k]:g}t_MPa"] = q
    foots = [lv["footprint_mean_MPa"] for lv in levels]
    if all(v is not None for v in foots):
        quantities["footprint_mean_MPa"] = assess(foots, h)
    verdict = singularity_verdict(
        quantities["peak_von_mises_MPa"], [lv["peak_von_mises"]["touches_fixed_node"] for lv in levels]
    )
    flags = []
    if verdict["status"] in ("singular", "suspected"):
        flags.append(
            {
                "code": SINGULARITY_CODE,
                "severity": "review",
                "message": (
                    f"peak von Mises stress at a fixed bore, singularity {verdict['status']} "
                    f"({verdict['reason']}): in linear elasticity a stress at a fixed edge does not "
                    "converge; the margin from it depends on the mesh (OD-57)"
                ),
                "target": levels[-1]["peak_von_mises"]["location"] if levels else None,
            }
        )
    for lv in levels:
        sj = lv.get("min_scaled_jacobian")
        if sj is not None and sj <= 0:
            flags.append(
                {
                    "code": "MESH_QUALITY",
                    "severity": "review",
                    "message": f"mesh factor {lv['factor']:g}: minimum scaled Jacobian {sj:.2f} <= 0 "
                    "(an inverted or degenerate curved element)",
                    "target": None,
                }
            )
    for item in failed:
        flags.append(
            {
                "code": "LEVEL_FAILED",
                "severity": "info",
                "message": f"mesh factor {item['factor']:g} could not be solved ({item['error'][:300]}); "
                f"the study reports the {len(levels)} coarser levels",
                "target": None,
            }
        )
    base_max, base_min = mesh_sizes(t, setup.holes)
    return {
        "study_version": STUDY_VERSION,
        "method": {
            "rule": "block 6 mesh_sizes: max = min(thickness, smallest hole) / 2, min = max / 4 "
            "(starting values, OD-57)",
            "rule_sizes_mm": [base_max, base_min],
            "factors": sorted(factors, reverse=True),
            "factors_note": "starting values, not plan values (OD-57); factor 1.0 is block 6's first mesh",
            "high_order_optimize": mesh_check.HIGH_ORDER_OPTIMIZE,
            "high_order_optimize_note": "Gmsh Mesh.HighOrderOptimize as block 6 meshes (mesh_check; "
            "starting value, OD-57); no re-mesh of an inverted level",
            "exclusion_mm": exclusions_mm,
            "exclusion_note": "away_peak excludes elements within d of a fixed bore surface; d in plate "
            "thicknesses, starting values (OD-57); Saint-Venant decay over about one section depth",
            "h": "representative size (V/N)^(1/3) (Celik et al. 2008)",
            "gci": f"Roache GCI, safety factor {GCI_SAFETY_FACTOR} (three or more grids), three finest "
            "levels (Celik et al. 2008)",
            "stress": "per element, the largest von Mises over its integration points (as block 6)",
            "assumptions": ASSUMPTIONS,
        },
        "inputs": {
            "step": SourceLocator(file_id=step_sha, version=model_version, confidence=1.0).model_dump(
                mode="json"
            ),
            "domain_pack": setup.pack,
            "materials_sha256": setup.materials_sha256,
            "load_cases_sha256": setup.load_cases_sha256,
            "load_case_row": setup.load_case_row.model_dump(mode="json"),
            "material_row": setup.card.row.model_dump(mode="json"),
            "material": {"grade": setup.card.grade, "fy_MPa": setup.card.fy, "gamma_M0": setup.card.gamma_M0},
            "illustrative_load": bool(setup.load_case.get("illustrative")),
            "outline_mm": setup.outline,
            "overrides": setup.overrides,
        },
        "allowable_MPa": setup.card.fy / setup.card.gamma_M0,
        "levels": levels,
        "skipped_factors": skipped,
        "failed_levels": failed,
        "quantities": quantities,
        "singularity": verdict,
        "flags": flags,
        "seconds": round(time.perf_counter() - started, 1),
    }


def summary_lines(study: dict[str, Any]) -> list[str]:
    """A short text table of a study, for the console and logs."""
    allow = study["allowable_MPa"]
    out = [
        f"{'factor':>6} {'elements':>9} {'nodes':>8} {'h mm':>6} {'peak':>8} {'margin':>6} "
        f"{'away1t':>8} {'away2t':>8} {'foot':>7} {'u mm':>7} {'mesh s':>7} {'solve s':>7}"
    ]
    for lv in study["levels"]:
        aw = [a.get("value_MPa") for a in lv["away_peak"]] + [None, None]
        peak = lv["peak_von_mises"]["value_MPa"]
        out.append(
            f"{lv['factor']:>6g} {lv['elements']:>9} {lv['nodes']:>8} {lv['h_mm']:>6.2f} {peak:>8.1f} "
            f"{allow / peak:>6.2f} {_f(aw[0]):>8} {_f(aw[1]):>8} {_f(lv['footprint_mean_MPa']):>7} "
            f"{lv['max_displacement_mm']:>7.3f} {lv['mesh_seconds']:>7.1f} {lv['solve_seconds']:>7.1f}"
        )
    for name, q in study["quantities"].items():
        rich = q.get("richardson") or {}
        changes = ", ".join("-" if c is None else f"{100 * c:+.1f}%" for c in q["relative_changes"])
        out.append(
            f"{name}: changes {changes}; {rich.get('convergence', 'two levels')}"
            + (f", p={rich['observed_order']:.2f}" if rich.get("observed_order") else "")
            + (f", extrapolated {rich['extrapolated']:.4g}" if rich.get("extrapolated") is not None else "")
            + (f", GCI {100 * rich['gci_fine']:.1f}%" if rich.get("gci_fine") is not None else "")
        )
    out.append(f"singularity: {study['singularity']['status']} ({study['singularity']['reason']})")
    for item in study.get("failed_levels", []):
        out.append(f"factor {item['factor']:g} failed after {item['seconds']} s: {item['error'][:300]}")
    if study.get("skipped_factors"):
        out.append(f"skipped factors: {', '.join(f'{f:g}' for f in study['skipped_factors'])}")
    return out


def _f(v: float | None) -> str:
    return "-" if v is None else f"{v:.1f}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m edp_b6_solvers.convergence", description=__doc__)
    parser.add_argument("--step", type=Path, required=True)
    parser.add_argument("--graph", type=Path, required=True, help="design graph JSON (block 2 output)")
    parser.add_argument("--pack", default="construction")
    parser.add_argument("--factors", type=float, nargs="+", default=list(DEFAULT_FACTORS))
    parser.add_argument("--thickness", type=float, default=None, help="thickness override, mm")
    parser.add_argument("--threads", type=int, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    graph = DesignGraph.model_validate_json(args.graph.read_text(encoding="utf-8"))
    study = run_study(
        args.step.read_bytes(),
        graph,
        args.pack,
        args.factors,
        overrides={"thickness": args.thickness} if args.thickness else None,
        step_uri=args.step.name,
        threads=args.threads,
    )
    print("\n".join(summary_lines(study)))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(study, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
