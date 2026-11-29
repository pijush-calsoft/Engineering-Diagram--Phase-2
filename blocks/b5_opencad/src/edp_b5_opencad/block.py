"""Block 5, OpenCAD Adapters, as a plug-in (plan §3, Phase 4): ``cad_script`` in, ``step`` out.

0. Refuses a script whose syntax tree imports anything but ``cadquery`` and ``math`` or reaches
   for an escape (``policy.py``; plan Phase 6 hardening "sandbox escape in generated code").
1. Runs the script in a separate process with a minimal environment and a time limit on its
   whole process tree (``runner.py``, ``sandbox.py``; plan Phase 4 OpenCAD task 1, deck slide 47
   "Sandbox runner").
2. Validity: ``BRepCheck_Analyzer``, exactly one solid, volume > 0 (plan Phase 4 OpenCAD task 1),
   measured with the probes below on a copy of the script's STEP in a check process that never
   runs generated code (``checker.py``), so the script cannot forge its own results.
3. Dimensional verification against the parameter table, which carries the drawing values
   (plan Phase 4 OpenCAD task 2). The parameter names tell the template apart:

   - plate (``length``, ``width``, ``thickness``): bounding box against the three sizes;
   - bracket (``flange_a``, ``flange_b``, ``width``, ``thickness``, ``bend_radius``): bounding
     box against flange B, width and flange A; probes across the sheet thickness of each flange
     and across the inner and outer bend radius;
   - both: three probes per hole (void at the centre, void just inside the drawn diameter,
     material just outside the bore).
4. Exports STEP and STL into the Data Fabric (plan Phase 4 OpenCAD task 3; glTF not yet).

Limits: the sandbox is a separate process with a time limit, not a container without network
(deck slide 47 "Container, no network"): containers are out of the POC (OD-21), so a script that
gets past the static check can still read and write files and open connections as the server's
user (docs/security/r1-security-review.md finding 4). The time limit
is ``EDP_SANDBOX_TIMEOUT_S``; unset, it is 120 s, the value shown on deck slide 79 (AD-1).
The plan leaves sandbox limits open (TBD-AC-4).
"""

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from edp_b5_opencad.policy import violations
from edp_b5_opencad.sandbox import minimal_env, python_cmd, run_tree
from edp_contracts import Artifact, BlockRequest, BlockResult, Flag, SourceLocator
from edp_contracts.artifacts.cad_script import CadScript
from edp_kit import ArtifactStore, pass_through, skip_reason

RUNNER = Path(__file__).with_name("runner.py")
CHECKER = Path(__file__).with_name("checker.py")
DEFAULT_TIMEOUT_S = 120.0  # deck slide 79, AD-1 mock-up "Timeout and retry: 120 s"
SIZE_TOL_MM = 1e-3  # generated geometry is exact; this only absorbs floating-point noise
# How far either side of a drawn surface a probe sits (bore wall; for brackets also the sheet
# faces and bend radii, capped there at a quarter of the thickness). A block setting, not a plan value.
PROBE_OFFSET_MM = 0.25


def timeout_s() -> float:
    value = os.environ.get("EDP_SANDBOX_TIMEOUT_S", "").strip()
    return float(value) if value else DEFAULT_TIMEOUT_S


PLATE_KEYS = ("length", "width", "thickness")
BRACKET_KEYS = ("flange_a", "flange_b", "width", "thickness", "bend_radius")


def template_of(params: dict[str, float]) -> str | None:
    """Which template's checks apply: ``bracket``, ``plate`` or None (no known parameter set)."""
    if set(BRACKET_KEYS) <= set(params):
        return "bracket"
    if set(PLATE_KEYS) <= set(params):
        return "plate"
    return None


def extents_for(params: dict[str, float]) -> list[tuple[str, int]]:
    """(parameter, bounding-box axis 0/1/2) pairs: the model's overall size on the drawing."""
    if template_of(params) == "bracket":
        return [("flange_b", 0), ("width", 1), ("flange_a", 2)]
    if template_of(params) == "plate":
        return [("length", 0), ("width", 1), ("thickness", 2)]
    return []


def probes_for(params: dict[str, float]) -> list[dict[str, Any]]:
    """Probe points for the template's outline and every hole ``<id>_x``, ``<id>_y``, ``<id>_diameter``."""
    template = template_of(params)
    if template == "bracket":
        return _bracket_probes(params)
    if template != "plate":
        return []
    cx, cy, mid = params["length"] / 2, params["width"] / 2, params["thickness"] / 2
    return _hole_probes(params, cx, cy, mid)


def _probe(feature: str, param: str, what: str, point: tuple[float, ...], inside: bool) -> dict[str, Any]:
    return {"feature": feature, "param": param, "what": what, "point": list(point), "expect_inside": inside}


def _bracket_probes(params: dict[str, float]) -> list[dict[str, Any]]:
    """Sheet thickness of both flanges, inner and outer bend radius, then the holes.

    Geometry as the bracket template builds it (block 4): x along flange B from the outer back
    face, y along the width, z up flange A, bend centre at (c, c) in the XZ profile with
    c = thickness + bend radius. Each probe pair sits ``off`` either side of a drawn surface.
    """
    a, b, w = params["flange_a"], params["flange_b"], params["width"]
    t, r = params["thickness"], params["bend_radius"]
    off = min(PROBE_OFFSET_MM, t / 4)  # keeps the "material" probe inside a thin sheet
    c, y, k = t + r, w / 2, 0.5**0.5
    xb, za = (c + b) / 2, (c + a) / 2  # middles of the two flat flanges
    # Flange B carries the holes: probe its thickness at the first spot clear of every bore.
    bores = [(params[f"{h}_x"], params[f"{h}_y"], params[f"{h}_diameter"] / 2) for h in _hole_ids(params)]
    spots = [(x, s) for x in (xb, (c + xb) / 2, (xb + b) / 2) for s in (y, w / 4, 3 * w / 4)]
    px, py = next(
        (
            (x, s)
            for x, s in spots
            if all((x - hx) ** 2 + (s - hy) ** 2 > (hr + PROBE_OFFSET_MM) ** 2 for hx, hy, hr in bores)
        ),
        spots[0],
    )
    out = [
        _probe("thickness", "thickness", "flange B material below its top face", (px, py, t - off), True),
        _probe("thickness", "thickness", "flange B ends at its drawn thickness", (px, py, t + off), False),
        _probe("thickness", "thickness", "flange A material inside its inner face", (t - off, y, za), True),
        _probe("thickness", "thickness", "flange A ends at its drawn thickness", (t + off, y, za), False),
    ]
    for dist, what, inside in (
        (r - off, "inside the inner bend radius is empty", False),
        (r + off, "material just outside the inner bend radius", True),
        (c - off, "material just inside the outer bend radius", True),
        (c + off, "outside the outer bend radius is empty", False),
    ):
        out.append(_probe("bend", "bend_radius", what, (c - dist * k, y, c - dist * k), inside))
    return out + _hole_probes(params, xb, y, t / 2)


def _hole_ids(params: dict[str, float]) -> list[str]:
    """Holes in the parameter table: every ``<id>_diameter`` with its ``<id>_x`` and ``<id>_y``."""
    ids = [n[: -len("_diameter")] for n in sorted(params) if n.endswith("_diameter")]
    return [h for h in ids if f"{h}_x" in params and f"{h}_y" in params]


def _hole_probes(params: dict[str, float], cx: float, cy: float, mid: float) -> list[dict[str, Any]]:
    """Three probes per hole at mid-thickness, stepping toward (cx, cy) so they stay in the part."""
    out = []
    for hid in _hole_ids(params):
        name = f"{hid}_diameter"
        x, y, r = params[f"{hid}_x"], params[f"{hid}_y"], params[name] / 2
        dx, dy = cx - x, cy - y  # step toward the part's centre so the probe stays in the part
        norm = (dx * dx + dy * dy) ** 0.5
        ux, uy = (dx / norm, dy / norm) if norm > 1e-9 else (1.0, 0.0)  # hole at the centre: step along x
        rim = (x + ux * (r - PROBE_OFFSET_MM), y + uy * (r - PROBE_OFFSET_MM), mid)
        wall = (x + ux * (r + PROBE_OFFSET_MM), y + uy * (r + PROBE_OFFSET_MM), mid)
        out.append(_probe(hid, name, "bore is empty", (x, y, mid), False))
        out.append(_probe(hid, name, "bore reaches its drawn diameter", rim, False))
        out.append(_probe(hid, name, "material outside the bore", wall, True))
    return out


class OpenCadAdapters:
    name = "b5_opencad"
    version = "0.2.0"
    accepts = {"cad_script"}
    produces = {"step"}

    def __init__(self, store: ArtifactStore | None = None) -> None:
        self._store = store

    @property
    def store(self) -> ArtifactStore:
        if self._store is None:
            from edp_fabric import FabricStore  # entry-point loading: local Fabric (ADR-0008)

            data_dir = os.environ.get("EDP_DATA_DIR")
            if not data_dir:
                raise RuntimeError(
                    "OpenCadAdapters needs a store, or EDP_DATA_DIR set to the local data folder"
                )
            self._store = FabricStore(Path(data_dir) / "fabric")
        return self._store

    def run(self, req: BlockRequest) -> BlockResult:
        reason = skip_reason(req)
        if reason:
            return pass_through(self.name, self.produces, req, reason)
        outputs: list[Artifact] = []
        flags: list[Flag] = []
        metrics: dict[str, object] = {}
        failed = False
        for i, art in enumerate(req.inputs):
            script = CadScript.model_validate_json(self.store.read(art.uri))
            params = {p.name: float(p.value) for p in script.parameters if isinstance(p.value, (int, float))}
            sources = {p.name: p.source for p in script.parameters}
            started = time.perf_counter()
            report, step, stl = self._execute(script.code, probes_for(params))
            seconds = round(time.perf_counter() - started, 3)
            if not report.get("ok"):
                failed = True
                code = "SCRIPT_REFUSED" if report.get("refused") else "SCRIPT_ERROR"
                flags.append(Flag(code=code, message=str(report.get("error")), severity="block"))
                metrics[art.uri] = {"seconds": seconds, "error": report.get("error")}
                continue
            checks, check_flags = self._verify(report, params, sources)
            flags += check_flags
            step_uri = self.store.write(req.run_id, self.name, f"model-{i}.step", step)
            stl_uri = self.store.write(req.run_id, self.name, f"model-{i}.stl", stl)
            outputs.append(Artifact(kind="step", uri=step_uri, schema_version="file", sources=art.sources))
            passed = sum(1 for c in checks if c["ok"])
            metrics[art.uri] = {
                "seconds": seconds,
                "valid_solid": report["valid"] and report["solids"] == 1 and report["volume"] > 0,
                "volume_mm3": report["volume"],
                "bbox_mm": report["bbox"],
                "checks": checks,
                "features_within_tolerance": passed / len(checks) if checks else None,
                "stl_uri": stl_uri,
                "script_uri": art.uri,
            }
        if failed:
            status = "failed"
        elif any(f.severity in ("review", "block") for f in flags):
            status = "needs_review"
        else:
            status = "ok"
        return BlockResult(run_id=req.run_id, status=status, outputs=outputs, flags=flags, metrics=metrics)

    def _execute(self, code: str, probes: list[dict[str, Any]]) -> tuple[dict[str, Any], bytes, bytes]:
        """Check the script (``policy``), run it in the sandbox, measure its STEP in a clean process."""
        refused = violations(code)
        if refused:
            return {"ok": False, "refused": True, "error": "script refused: " + "; ".join(refused)}, b"", b""
        return self._run(code, probes)

    def _run(self, code: str, probes: list[dict[str, Any]]) -> tuple[dict[str, Any], bytes, bytes]:
        """The sandbox run behind the static check (process layers only; tests call it directly).

        The runner gets a minimal environment, runs without ``site`` and inside a Job Object or
        process group that ends after it (``sandbox``). Its own report is trusted for nothing but the
        script's error message. The STEP it leaves is copied out of the script's folder and measured
        by ``checker.py``, a process that never runs generated code, started alongside the runner so
        the two CadQuery imports overlap.
        """
        limit = timeout_s()
        with (
            tempfile.TemporaryDirectory(prefix="edp-sandbox-", ignore_cleanup_errors=True) as tmp,
            tempfile.TemporaryDirectory(prefix="edp-check-", ignore_cleanup_errors=True) as ctmp,
        ):
            work, check = Path(tmp), Path(ctmp)
            (work / "script.py").write_text(code, encoding="utf-8")
            with subprocess.Popen(
                python_cmd(CHECKER),
                cwd=check,
                env=minimal_env(check),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as checker:
                try:
                    report, step = self._run_script(work, limit)
                    if not report["ok"]:
                        return report, b"", b""
                    (check / "model.step").write_bytes(step)
                    request = {
                        "step": str(check / "model.step"),
                        "stl": str(check / "model.stl"),
                        "probes": probes,
                    }
                    measured = _ask(checker, request, limit)
                finally:
                    if checker.poll() is None:
                        checker.kill()
            if not measured.get("ok"):
                return {"ok": False, "error": f"STEP check: {measured.get('error')}"}, b"", b""
            return measured, step, (check / "model.stl").read_bytes()

    @staticmethod
    def _run_script(work: Path, limit: float) -> tuple[dict[str, Any], bytes]:
        """Run ``work/script.py`` under the runner; ("ok" or the error, the STEP bytes it left)."""
        log = work / "runner.log"  # stdout and stderr: a file, never a pipe a child could hold open
        outcome = run_tree(python_cmd(RUNNER, str(work)), work, minimal_env(work), limit, log)
        tail = log.read_text(encoding="utf-8", errors="replace")[-400:].strip() if log.is_file() else ""
        if outcome.timed_out:
            return {"ok": False, "error": f"script ran longer than {limit:g} s"}, b""
        try:
            said = json.loads((work / "report.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            said = None
        if not isinstance(said, dict):
            detail = f" (exit code {outcome.returncode}{': ' + tail if tail else ''})"
            return {"ok": False, "error": "sandbox process ended without a report" + detail}, b""
        if said.get("ok") is not True:
            return {"ok": False, "error": str(said.get("error"))}, b""
        step_path = work / "model.step"
        if not step_path.is_file():
            return {"ok": False, "error": "sandbox process wrote no STEP file"}, b""
        return {"ok": True}, step_path.read_bytes()

    @staticmethod
    def _verify(
        report: dict[str, Any], params: dict[str, float], sources: dict[str, SourceLocator]
    ) -> tuple[list[dict[str, Any]], list[Flag]]:
        checks: list[dict[str, Any]] = []
        flags: list[Flag] = []
        if not report["valid"] or report["solids"] != 1 or report["volume"] <= 0:
            flags.append(
                Flag(
                    code="INVALID_SOLID",
                    message=(
                        f"valid={report['valid']}, solids={report['solids']}, volume={report['volume']:g}"
                    ),
                    severity="review",
                )
            )
        lo, hi = report["bbox"][:3], report["bbox"][3:]
        for name, axis in extents_for(params):
            measured = hi[axis] - lo[axis]
            ok = abs(measured - params[name]) <= SIZE_TOL_MM
            checks.append({"feature": name, "expected": params[name], "measured": measured, "ok": ok})
            if not ok:
                flags.append(
                    Flag(
                        code="DIMENSION_MISMATCH",
                        target=sources.get(name),
                        message=f"{name}: model {measured:g} mm, drawing {params[name]:g} mm",
                    )
                )
        for p in report["probes"]:
            checks.append({"feature": p["feature"], "check": p["what"], "ok": p["ok"]})
            if not p["ok"]:
                flags.append(
                    Flag(
                        code="DIMENSION_MISMATCH",
                        target=sources.get(p.get("param") or f"{p['feature']}_diameter"),
                        message=f"{p['feature']}: {p['what']} failed at {p['point']}",
                    )
                )
        return checks, flags


def _ask(checker: subprocess.Popen[bytes], request: dict[str, Any], limit: float) -> dict[str, Any]:
    """Send the check process its one request and read its one-line JSON answer."""
    try:
        out, err = checker.communicate(json.dumps(request).encode() + b"\n", timeout=limit)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"ran longer than {limit:g} s"}
    lines = [ln for ln in out.decode("utf-8", "replace").splitlines() if ln.strip()]
    try:
        answer = json.loads(lines[-1])
    except (IndexError, ValueError):
        answer = None
    if not isinstance(answer, dict):
        tail = err.decode("utf-8", "replace")[-400:].strip()
        return {
            "ok": False,
            "error": f"no answer (exit code {checker.returncode}){': ' + tail if tail else ''}",
        }
    return answer
