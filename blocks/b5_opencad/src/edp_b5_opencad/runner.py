"""Sandbox runner: executes one generated CadQuery script in its own process and exports its STEP.

Run as ``python -I -S runner.py <workdir> -- <site-packages...>`` with a minimal environment, inside
a Job Object (Windows) or process group (POSIX) that block 5 ends after the run (``sandbox.py``).
The work folder holds ``script.py``; the runner writes ``model.step`` and ``report.json`` there.

Nothing the runner writes is trusted: the script runs in this process and can write the same files.
``report.json`` gives only "ran" or the script's error message. Block 5 copies the STEP out of this
folder and measures it in a separate check process that never runs generated code (``checker.py``;
docs/security/r1-security-review.md finding 5). Plan Phase 6 hardening: "sandbox escape in
generated code"; deck slide 47 "Sandbox runner". This file imports only cadquery, never platform code.
"""

import json
import sys
import traceback
from pathlib import Path


def main(workdir: Path) -> int:
    report: dict = {"ok": False}
    try:
        import cadquery as cq

        namespace: dict = {"__name__": "__sandbox__"}
        exec(compile((workdir / "script.py").read_text(encoding="utf-8"), "script.py", "exec"), namespace)
        result = namespace.get("result")
        if not isinstance(result, cq.Workplane):
            raise TypeError("the script must assign a CadQuery Workplane to 'result'")
        if not isinstance(result.val(), cq.Shape):
            raise TypeError("the script's result holds no solid shape")
        cq.exporters.export(result, str(workdir / "model.step"))
        report = {"ok": True}
    except Exception as exc:  # reported back to block 5 as a structured error
        report = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()}
    (workdir / "report.json").write_text(json.dumps(report), encoding="utf-8")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    cut = args.index("--") if "--" in args else len(args)
    sys.path.extend(args[cut + 1 :])  # site-packages only: started with -S, no .pth file is read
    raise SystemExit(main(Path(args[0])))
