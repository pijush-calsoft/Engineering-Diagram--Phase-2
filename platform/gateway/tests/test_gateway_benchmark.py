"""Nightly benchmark (ADR-0013) with a fake backend: no network, no key, no cost."""

import json
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from edp_gateway import Gateway, GatewayConfig, benchmark
from edp_gateway import __main__ as cli
from edp_gateway.backend import EmbeddingReply, Reply

NOW = datetime(2026, 11, 30, 2, 0, tzinfo=UTC)

RIGHT = {
    "PlateFields": {"material": "S355JR", "thickness_mm": 20, "hole_count": 4, "hole_diameter_mm": 22},
    "Rewrite": {
        "text": "A 300 by 300 by 20 base plate in S355JR with 4 holes of 22 on a 210 PCD, "
        "tolerance ISO 2768-mK."
    },
    "SquareCount": {"squares": 3},
}


class OracleBackend:
    """Answers each benchmark task by its output schema; ``wrong`` replaces some answers."""

    def __init__(self, wrong: dict[str, str] | None = None, cost: float | None = 0.001):
        self.wrong = wrong or {}
        self.cost = cost
        self.calls: list[dict[str, Any]] = []

    def complete(self, model: str, messages: list[dict[str, Any]], **options: Any) -> Reply:
        name = options["response_format"]["json_schema"]["name"]
        self.calls.append({"model": model, "schema": name, "messages": messages})
        if name in self.wrong:
            text = self.wrong[name]
        elif name == "Verdict":
            text = json.dumps({"faithful": "0.26" not in json.dumps(messages)})
        else:
            text = json.dumps(RIGHT[name])
        return Reply(text, model, 100, 20, self.cost, "test" if self.cost is not None else None)

    def embed(self, model: str, texts: list[str], **options: Any) -> EmbeddingReply:
        raise AssertionError("the benchmark makes no embedding calls")


def config(tmp_path: Path, models: dict[str, str] | None = None, key: str = "test-key") -> GatewayConfig:
    return GatewayConfig(
        api_key=key,
        provider="openai",
        models=models if models is not None else {"text": "m-text", "judge": "m-judge", "vision": "m-vision"},
        embedding_model=None,
        budget_usd=None,
        redact_terms=(),
        timeout_s=None,
        max_retries=None,
        data_dir=tmp_path,
    )


def test_all_tasks_pass_with_right_answers_and_a_dated_result_is_written(tmp_path):
    fake = OracleBackend()
    gw = Gateway(config(tmp_path), backend=fake)
    code, path = benchmark.run(gw, tmp_path / "bench", now=NOW)
    assert code == 0 and path.name == "benchmark-20261130T020000Z.json"
    r = json.loads(path.read_text(encoding="utf-8"))
    assert r["status"] == "passed" and r["passed"] == r["total"] == len(benchmark.TASKS)
    assert {t["role"] for t in r["tasks"]} == {"text", "judge", "vision"}
    assert r["roles_skipped"] == {}
    assert {c["model"] for c in fake.calls} == {"openai/m-text", "openai/m-judge", "openai/m-vision"}
    vision = next(c for c in fake.calls if c["schema"] == "SquareCount")
    assert vision["messages"][1]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
    u = r["usage"]
    assert u["calls"] == len(benchmark.TASKS) and u["statuses"] == {"ok": len(benchmark.TASKS)}
    assert abs(u["cost_usd"] - 0.001 * len(benchmark.TASKS)) < 1e-12
    assert u["by_role"]["judge"]["calls"] == 2 and u["by_role"]["text"]["input_tokens"] == 200
    rows = gw.usage.calls()
    assert {row["service"] for row in rows} == {benchmark.SERVICE} and {row["run_id"] for row in rows} == {
        r["run_id"]
    }
    assert all(row["prompt_version"].startswith(benchmark.BENCHMARK_VERSION) for row in rows)


def test_wrong_fields_changed_numbers_and_invalid_json_fail_their_checks(tmp_path):
    fake = OracleBackend(
        wrong={
            "PlateFields": json.dumps(RIGHT["PlateFields"] | {"thickness_mm": 30}),
            "Rewrite": json.dumps(
                {"text": "A 300 by 300 by 25 plate, S355JR, 4 holes of 22 on 210, ISO 2768-mK."}
            ),
            "SquareCount": "three",
        }
    )
    code, path = benchmark.run(Gateway(config(tmp_path), backend=fake), tmp_path, now=NOW)
    assert code == 1
    r = json.loads(path.read_text(encoding="utf-8"))
    checks = {t["task_id"]: t["checks"] for t in r["tasks"]}
    assert checks["text-extract-plate"] == {"valid_output": True, "fields_exact": False}
    assert checks["text-rewrite-keep-numbers"] == {"valid_output": True, "numbers_unchanged": False}
    assert checks["vision-count-squares"] == {"valid_output": False, "fields_exact": False}
    assert checks["judge-faithful"]["fields_exact"] and checks["judge-number-changed"]["fields_exact"]
    assert r["status"] == "failed" and r["passed"] == 2
    vision = next(t for t in r["tasks"] if t["task_id"] == "vision-count-squares")
    assert vision["status"] == "invalid_output" and r["usage"]["statuses"] == {"error": 1, "ok": 4}


def test_judge_that_always_says_faithful_fails_the_changed_number_task(tmp_path):
    fake = OracleBackend(wrong={"Verdict": '{"faithful": true}'})
    code, path = benchmark.run(Gateway(config(tmp_path), backend=fake), tmp_path, now=NOW)
    r = json.loads(path.read_text(encoding="utf-8"))
    assert code == 1 and [t["task_id"] for t in r["tasks"] if not t["passed"]] == ["judge-number-changed"]


def test_unconfigured_roles_are_skipped_and_named(tmp_path):
    fake = OracleBackend()
    code, path = benchmark.run(Gateway(config(tmp_path, {"text": "m-text"}), backend=fake), tmp_path, now=NOW)
    r = json.loads(path.read_text(encoding="utf-8"))
    assert code == 0 and {t["role"] for t in r["tasks"]} == {"text"}
    assert r["roles_skipped"] == {
        "judge": "EDP_LLM_MODEL_JUDGE not set",
        "vision": "EDP_LLM_MODEL_VISION not set",
    }


def test_no_key_says_so_runs_nothing_and_still_writes_a_result(tmp_path, capsys):
    gw = Gateway(config(tmp_path, key=""))  # no backend, no key
    code = cli.main(["benchmark", "--out", str(tmp_path / "b")], gw=gw)
    out = capsys.readouterr().out
    assert code == 2 and "skipped (OPENAI_API_KEY is not set" in out
    (path,) = (tmp_path / "b").glob("benchmark-*.json")
    r = json.loads(path.read_text(encoding="utf-8"))
    assert r["status"] == "skipped" and r["tasks"] == [] and r["usage"]["calls"] == 0
    assert gw.usage.calls() == []


def test_no_benchmarked_role_configured_is_a_skip(tmp_path):
    gw = Gateway(config(tmp_path, {"code": "m-code"}), backend=OracleBackend())
    code, path = benchmark.run(gw, tmp_path, now=NOW)
    assert code == 2 and json.loads(path.read_text(encoding="utf-8"))["reason"].startswith(
        "no benchmarked role"
    )


def test_cli_benchmark_prints_a_summary_with_unknown_costs(tmp_path, capsys):
    gw = Gateway(config(tmp_path, {"text": "m-text"}), backend=OracleBackend(cost=None))
    assert cli.main(["benchmark"], gw=gw) == 0
    out = capsys.readouterr().out
    assert "text-extract-plate: pass" in out and f"unknown_cost_calls={2}" in out
    assert list((tmp_path / "gateway" / "benchmark").glob("benchmark-*.json"))


def test_numbers_helper_and_png_squares():
    assert benchmark.numbers("ISO 2768-mK, 300 X 300 X 20, 0.62") == sorted(
        ["2768", "300", "300", "20", "0.62"]
    )
    png = benchmark.png_squares(3)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    idat = png[png.index(b"IDAT") + 4 : png.index(b"IEND") - 8]
    raw = zlib.decompress(idat)
    assert len(raw) == 64 * 65 and raw.count(b"\x00") > 3 * 10 * 10  # filter bytes plus the black pixels
