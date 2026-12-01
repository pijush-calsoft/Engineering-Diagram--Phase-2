"""Nightly gateway benchmark (plan Phase 1: "nightly benchmark job"; ADR-0013).

A fixed set of synthetic tasks per configured role (``text``, ``judge``, and ``vision`` when a
vision model is set) goes through the gateway like any block call, so routing, redaction, the
budget and the usage log all apply. Every task is scored by deterministic checks only:

- ``valid_output``: the reply is JSON that matches the task's output model,
- ``fields_exact``: each expected field has exactly the expected value,
- ``numbers_unchanged``: the numbers in the reply are the numbers in the input, no more, no fewer.

No model grades another model here. DeepEval, named in plan §4.1 for benchmark scores, is not
used: it brings its own model client and telemetry (OD-66, ADR-0013).

The task set and its expected answers are starting choices, not plan values (OD-78). Changing a
task changes its ``prompt_version``, so results stay comparable by version.
"""

import json
import re
import struct
import time
import uuid
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from edp_gateway.gateway import CompletionRequest, Gateway, GatewayError, Image, OutputInvalid

SERVICE = "gateway-benchmark"
BENCHMARK_VERSION = "bench-1"
_NUMBER = re.compile(r"\d+(?:\.\d+)?")  # unsigned: a hyphen in "2768-mK" is not a sign


def numbers(text: str) -> list[str]:
    """Numbers in ``text`` as written, sorted (a multiset: repeats count)."""
    return sorted(_NUMBER.findall(text))


def png_squares(count: int, size: int = 64, square: int = 10) -> bytes:
    """A white greyscale PNG with ``count`` black squares in a row; no imaging library needed."""
    gap = (size - count * square) // (count + 1)
    if gap < 2:
        raise ValueError("too many squares for the image size")
    top = (size - square) // 2
    rows = []
    for y in range(size):
        row = bytearray([255] * size)
        if top <= y < top + square:
            for i in range(count):
                x0 = gap + i * (square + gap)
                row[x0 : x0 + square] = bytes(square)
        rows.append(b"\x00" + bytes(row))  # filter type 0 per scanline

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)  # 8-bit greyscale
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"".join(rows)))
        + chunk(b"IEND", b"")
    )


# Output models (the gateway sends their JSON schema and validates the reply against it).


class PlateFields(BaseModel):
    material: str
    thickness_mm: float
    hole_count: int
    hole_diameter_mm: float


class Rewrite(BaseModel):
    text: str


class Verdict(BaseModel):
    faithful: bool


class SquareCount(BaseModel):
    squares: int


@dataclass(frozen=True)
class Task:
    task_id: str
    role: str
    instructions: str
    inputs: tuple[str, ...]
    output_model: type[BaseModel]
    expected: dict[str, Any] = field(default_factory=dict)  # field -> exact value
    numbers_from: str | None = None  # check numbers in this reply field against the inputs
    image: Callable[[], bytes] | None = None

    @property
    def prompt_version(self) -> str:
        return f"{BENCHMARK_VERSION}-{self.task_id}"


_NOTE = "BASE PLATE 300 X 300 X 20, MATERIAL S355JR, 4 HOLES DIA 22 ON PCD 210, GENERAL TOLERANCE ISO 2768-mK"
_TEMPLATE = "The plate passes the stress check with a utilisation of 0.62 at load case 3."

TASKS: tuple[Task, ...] = (
    Task(
        task_id="text-extract-plate",
        role="text",
        instructions=(
            "Read the drawing note and return the plate material, the plate thickness in mm, "
            "the number of holes and the hole diameter in mm. The thickness is the last of the "
            "three plate dimensions."
        ),
        inputs=(_NOTE,),
        output_model=PlateFields,
        expected={"material": "S355JR", "thickness_mm": 20.0, "hole_count": 4, "hole_diameter_mm": 22.0},
    ),
    Task(
        task_id="text-rewrite-keep-numbers",
        role="text",
        instructions=(
            "Rewrite the drawing note as one plain English sentence in the field text. Keep every "
            "number exactly as written, add no other number, and do not spell numbers as words."
        ),
        inputs=(_NOTE,),
        output_model=Rewrite,
        numbers_from="text",
    ),
    Task(
        task_id="judge-faithful",
        role="judge",
        instructions=(
            "Data element 1 is a source statement, data element 2 a rewrite of it. Set faithful "
            "to true only if the rewrite states the same facts with the same numbers."
        ),
        inputs=(_TEMPLATE, "At load case 3 the plate passes the stress check; utilisation is 0.62."),
        output_model=Verdict,
        expected={"faithful": True},
    ),
    Task(
        task_id="judge-number-changed",
        role="judge",
        instructions=(
            "Data element 1 is a source statement, data element 2 a rewrite of it. Set faithful "
            "to true only if the rewrite states the same facts with the same numbers."
        ),
        inputs=(_TEMPLATE, "At load case 3 the plate passes the stress check; utilisation is 0.26."),
        output_model=Verdict,
        expected={"faithful": False},
    ),
    Task(
        task_id="vision-count-squares",
        role="vision",
        instructions="Count the filled black squares in the image and return the count.",
        inputs=(),
        output_model=SquareCount,
        expected={"squares": 3},
        image=lambda: png_squares(3),
    ),
)


def score(task: Task, parsed: BaseModel | None) -> dict[str, bool]:
    checks = {"valid_output": parsed is not None}
    if task.expected:
        checks["fields_exact"] = parsed is not None and all(
            getattr(parsed, k, None) == v for k, v in task.expected.items()
        )
    if task.numbers_from:
        reply = str(getattr(parsed, task.numbers_from, "")) if parsed is not None else ""
        checks["numbers_unchanged"] = parsed is not None and numbers(reply) == numbers(" ".join(task.inputs))
    return checks


def run_task(gw: Gateway, task: Task, run_id: str) -> dict[str, Any]:
    req = CompletionRequest(
        service=SERVICE,
        role=task.role,  # type: ignore[arg-type]
        prompt_version=task.prompt_version,
        data_class="synthetic",
        instructions=task.instructions,
        inputs=list(task.inputs),
        images=[Image(data=task.image())] if task.image else [],
        run_id=run_id,
    )
    out: dict[str, Any] = {"task_id": task.task_id, "role": task.role, "prompt_version": task.prompt_version}
    started = time.perf_counter()
    parsed: BaseModel | None = None
    try:
        res = gw.complete(req, output_model=task.output_model)
        parsed = res.parsed
        out |= {"status": "ok", "call_id": res.usage.call_id, "model": res.usage.model}
        out["reply"] = parsed.model_dump() if parsed is not None else None  # synthetic task: safe to keep
    except OutputInvalid as e:
        out |= {"status": "invalid_output", "error": str(e)}
    except GatewayError as e:
        out |= {"status": "error", "error": f"{type(e).__name__}: {e}"}
    except Exception as e:  # noqa: BLE001 - a provider error fails this task, the run goes on
        out |= {"status": "error", "error": type(e).__name__}
    out["wall_ms"] = round((time.perf_counter() - started) * 1000, 1)
    out["checks"] = score(task, parsed)
    out["passed"] = all(out["checks"].values())
    return out


def usage_summary(gw: Gateway, run_id: str) -> dict[str, Any]:
    rows = [r for r in gw.usage.calls() if r["run_id"] == run_id]
    by_role: dict[str, dict[str, Any]] = {}
    for r in rows:
        s = by_role.setdefault(
            r["role"], {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "latency_ms": []}
        )
        s["calls"] += 1
        s["input_tokens"] += r["input_tokens"] or 0
        s["output_tokens"] += r["output_tokens"] or 0
        s["cost_usd"] += r["cost_usd"] or 0.0
        if r["latency_ms"] is not None:
            s["latency_ms"].append(r["latency_ms"])
    return {
        "calls": len(rows),
        "statuses": {st: sum(r["status"] == st for r in rows) for st in sorted({r["status"] for r in rows})},
        "cost_usd": sum(r["cost_usd"] or 0.0 for r in rows),
        "cost_unknown_calls": sum(r["status"] == "ok" and r["cost_usd"] is None for r in rows),
        "by_role": by_role,
    }


def run(
    gw: Gateway, out_dir: Path, now: datetime | None = None, tasks: tuple[Task, ...] = TASKS
) -> tuple[int, Path]:
    """Run the benchmark and write ``benchmark-<UTC timestamp>.json``.

    Exit code: 0 every task of every configured role passed; 1 a task failed; 2 nothing could
    run (no key, or no benchmarked role configured). A result file is written in every case,
    so a skipped night shows in the history.
    """
    now = now or datetime.now(UTC)
    run_id = f"{SERVICE}-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    roles = sorted({t.role for t in tasks})
    configured = [r for r in roles if r in gw.config.models]
    result: dict[str, Any] = {
        "benchmark_version": BENCHMARK_VERSION,
        "run_id": run_id,
        "started_utc": now.isoformat(timespec="seconds"),
        "provider": gw.config.provider,
        "models": {r: gw.config.models[r] for r in configured},
        "roles_skipped": {r: f"EDP_LLM_MODEL_{r.upper()} not set" for r in roles if r not in configured},
        "tasks": [],
    }
    if not gw.can_call:
        result |= {"status": "skipped", "reason": "OPENAI_API_KEY is not set in the environment or .env"}
        code = 2
    elif not configured:
        result |= {"status": "skipped", "reason": "no benchmarked role has a model configured"}
        code = 2
    else:
        result["tasks"] = [run_task(gw, t, run_id) for t in tasks if t.role in configured]
        passed = sum(t["passed"] for t in result["tasks"])
        result |= {
            "status": "passed" if passed == len(result["tasks"]) else "failed",
            "passed": passed,
            "total": len(result["tasks"]),
        }
        code = 0 if result["status"] == "passed" else 1
    result["usage"] = usage_summary(gw, run_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"benchmark-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    return code, path


def report(path: Path) -> str:
    """Short text summary of a result file, for the console log."""
    r = json.loads(path.read_text(encoding="utf-8"))
    lines = [f"benchmark {r['run_id']}: {r['status']}" + (f" ({r['reason']})" if "reason" in r else "")]
    for role, why in r["roles_skipped"].items():
        lines.append(f"  {role:7} skipped: {why}")
    for t in r["tasks"]:
        failed = [k for k, ok in t["checks"].items() if not ok]
        verdict = "pass" if t["passed"] else f"FAIL {', '.join(failed)}"
        lines.append(f"  {t['role']:7} {t['task_id']}: {verdict} ({t['status']}, {t['wall_ms']} ms)")
    u = r["usage"]
    lines.append(
        f"  calls={u['calls']} cost_usd={u['cost_usd']:.6f} unknown_cost_calls={u['cost_unknown_calls']}"
    )
    lines.append(f"  result: {path}")
    return "\n".join(lines)
