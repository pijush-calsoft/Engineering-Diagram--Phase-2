"""STEP check process: measures a STEP file that a sandbox run produced, without running any script.

Run as ``python -I -S checker.py -- <site-packages...>`` with a minimal environment, in a folder of
its own. It imports CadQuery and OCP first (block 5 starts it alongside the runner, so the two
imports overlap), then reads one JSON request on stdin::

    {"step": "<path>", "stl": "<path>", "probes": [{"point": [x, y, z], "expect_inside": bool, ...}]}

and answers with one JSON line on stdout: ``ok``, ``valid`` (``BRepCheck_Analyzer``), ``solids``,
``volume``, ``bbox`` and every probe with ``inside`` and ``ok``; it also writes the STL from the
STEP. A script cannot forge these figures: they come from the STEP bytes block 5 copied out of the
sandbox folder, measured here (docs/security/r1-security-review.md finding 5; plan Phase 4 OpenCAD
tasks 1 and 2). This file imports only cadquery and OCP, never platform code.
"""

import json
import sys
import traceback


def check(request: dict) -> dict:
    import cadquery as cq
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.BRepGProp import BRepGProp
    from OCP.gp import gp_Pnt
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_IN, TopAbs_OUT

    Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")  # as the runner's export (CadQuery default)
    reader = STEPControl_Reader()
    if reader.ReadFile(request["step"]) != IFSelect_RetDone:
        raise ValueError("the STEP file could not be read")
    reader.TransferRoots()
    if reader.NbShapes() == 0:
        raise ValueError("the STEP file holds no shape")
    shape = cq.Shape.cast(reader.OneShape())  # one root as is; several in one compound
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape.wrapped, props)
    bb = shape.BoundingBox()
    probes = []
    for probe in request["probes"]:
        state = BRepClass3d_SolidClassifier(shape.wrapped, gp_Pnt(*probe["point"]), 1e-6).State()
        inside = state == TopAbs_IN
        probes.append(
            {
                **probe,
                "inside": inside,
                "ok": inside == probe["expect_inside"] and state in (TopAbs_IN, TopAbs_OUT),
            }
        )
    cq.exporters.export(cq.Workplane("XY").newObject([shape]), request["stl"])
    return {
        "ok": True,
        "valid": bool(BRepCheck_Analyzer(shape.wrapped).IsValid()),
        "solids": len(shape.Solids()),
        "volume": props.Mass(),
        "bbox": [bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax],
        "probes": probes,
    }


def main() -> int:
    try:
        import cadquery  # noqa: F401  (load before the request arrives: overlaps the runner's import)
        import OCP.STEPControl  # noqa: F401
    except Exception as exc:
        sys.stdin.read()
        print(json.dumps({"ok": False, "error": f"check process: {type(exc).__name__}: {exc}"}))
        return 0
    try:
        report = check(json.loads(sys.stdin.readline()))
    except Exception as exc:
        report = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()}
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    cut = args.index("--") if "--" in args else len(args)
    sys.path.extend(args[cut + 1 :])  # site-packages only: started with -S, no .pth file is read
    raise SystemExit(main())
