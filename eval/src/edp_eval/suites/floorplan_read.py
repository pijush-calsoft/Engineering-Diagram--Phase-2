"""Floor-plan reading accuracy on the synthetic set (floor-plan phase C; OD-82).

Reads each ``fp-*.dxf`` with ``edp_floorplan.read`` and compares the plan with its label:

- footprint within 1 mm; levels found;
- rooms matched by level and name: recall, precision, area error (m², absolute), type agreement;
- doors: the pairs of rooms each door joins (and the entrance's room), recall and precision;
- windows: count per room;
- a drawing that fails to read counts as missing everything.

Neither the plan nor the deck sets reading targets for floor plans; the results are measured, not judged
(OD-82).

Usage: ``uv run python -m edp_eval.suites.floorplan_read --golden eval/golden/data/floorplans [--out FILE]``
"""

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from edp_floorplan import load_layout
from edp_floorplan.pack import load_json
from edp_floorplan.read import ReadError, read_dxf


def _doors(plan: dict[str, Any]) -> Counter[tuple[str, ...]]:
    names = {r["id"]: (r["level"], r["name"]) for r in plan["rooms"]}
    out: Counter[tuple[str, ...]] = Counter()
    for o in plan["openings"]:
        if o["kind"] == "window":
            continue
        key = tuple(sorted(f"{names[c][0]}:{names[c][1]}" for c in o["connects"] if c in names))
        out[(o["kind"], *key)] += 1
    return out


def _windows(plan: dict[str, Any]) -> Counter[str]:
    names = {r["id"]: f"{r['level']}:{r['name']}" for r in plan["rooms"]}
    return Counter(
        names[c] for o in plan["openings"] if o["kind"] == "window" for c in o["connects"] if c in names
    )


def score(truth: dict[str, Any], got: dict[str, Any] | None) -> dict[str, Any]:
    t_rooms = {(r["level"], r["name"]): r for r in truth["rooms"]}
    if got is None:
        return {"read": False, "rooms_truth": len(t_rooms), "rooms_found": 0, "rooms_matched": 0}
    g_rooms = {(r["level"], r["name"]): r for r in got["rooms"]}
    matched = [k for k in t_rooms if k in g_rooms]
    errors = [abs(g_rooms[k]["area_m2"] - t_rooms[k]["area_m2"]) for k in matched]
    t_doors, g_doors = _doors(truth), _doors(got)
    t_win, g_win = _windows(truth), _windows(got)
    return {
        "read": True,
        "footprint_ok": all(
            abs(a - b) <= 1.0 for a, b in zip(truth["footprint"], got["footprint"], strict=True)
        ),
        "levels_ok": len(truth["levels"]) == len(got["levels"]),
        "rooms_truth": len(t_rooms),
        "rooms_found": len(g_rooms),
        "rooms_matched": len(matched),
        "area_errors": errors,
        "types_ok": sum(1 for k in matched if g_rooms[k]["type"] == t_rooms[k]["type"]),
        "doors_truth": sum(t_doors.values()),
        "doors_found": sum(g_doors.values()),
        "doors_matched": sum((t_doors & g_doors).values()),
        "windows_truth": sum(t_win.values()),
        "windows_found": sum(g_win.values()),
        "windows_matched": sum((t_win & g_win).values()),
    }


def run(golden: Path) -> dict[str, Any]:
    layout = load_layout()
    reading = load_json("residential", "reading.json")
    per: dict[str, Any] = {}
    for dxf in sorted(golden.glob("fp-*.dxf")):
        label = json.loads(dxf.with_suffix(".json").read_text(encoding="utf-8"))
        try:
            res = read_dxf(dxf.read_bytes(), dxf.stem, "synthetic", reading, layout)
            got = json.loads(res.plan.model_dump_json())
            codes = sorted({f.code for f in res.flags})
        except ReadError as exc:
            got, codes = None, [f"READ_ERROR: {exc}"]
        per[dxf.stem] = score(label["plan"], got) | {"style": label["style"], "flags": codes}
    return {"drawings": per, "summary": summarise(per)}


def summarise(per: dict[str, Any]) -> dict[str, Any]:
    def by(style: str | None) -> dict[str, Any]:
        rows = [r for r in per.values() if style is None or r["style"] == style]
        if not rows:
            return {}
        errs = [e for r in rows for e in r.get("area_errors", [])]

        def ratio(a: str, b: str) -> float | None:
            den = sum(r.get(b, 0) for r in rows)
            return round(sum(r.get(a, 0) for r in rows) / den, 4) if den else None

        return {
            "drawings": len(rows),
            "read": sum(1 for r in rows if r["read"]),
            "footprint_ok": sum(1 for r in rows if r.get("footprint_ok")),
            "levels_ok": sum(1 for r in rows if r.get("levels_ok")),
            "room_recall": ratio("rooms_matched", "rooms_truth"),
            "room_precision": ratio("rooms_matched", "rooms_found"),
            "room_type_agreement": ratio("types_ok", "rooms_matched"),
            "area_error_mean_m2": round(statistics.fmean(errs), 4) if errs else None,
            "area_error_max_m2": round(max(errs), 4) if errs else None,
            "door_recall": ratio("doors_matched", "doors_truth"),
            "door_precision": ratio("doors_matched", "doors_found"),
            "window_recall": ratio("windows_matched", "windows_truth"),
            "window_precision": ratio("windows_matched", "windows_found"),
        }

    return {"all": by(None), **{f"style_{s}": by(s) for s in ("A", "B", "C")}}


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m edp_eval.suites.floorplan_read", description=__doc__)
    ap.add_argument("--golden", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    result = run(args.golden)
    print(json.dumps(result["summary"], indent=2))
    if args.out:
        args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
