"""Block 5's process control (sandbox.py): minimal environment and a time limit on the whole process tree."""

import os
import sys
import time
from pathlib import Path

import pytest

from edp_b5_opencad import sandbox


def test_minimal_env_carries_no_server_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("EDP_DATA_DIR", "server-only")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-key")
    env = sandbox.minimal_env(tmp_path)
    assert not any(k.startswith("EDP_") or "KEY" in k for k in env)
    assert env["TEMP"] == env["TMP"] == env["HOME"] == str(tmp_path)
    assert os.path.dirname(sys.executable) in env["PATH"].split(os.pathsep)
    if os.name == "nt":
        assert env["USERPROFILE"] == str(tmp_path) and env["SYSTEMROOT"] == os.environ["SYSTEMROOT"]


def test_python_cmd_runs_isolated_without_site(tmp_path):
    cmd = sandbox.python_cmd(tmp_path / "x.py", "arg")
    assert cmd[:3] == [sys.executable, "-I", "-S"] and cmd[3:6] == [str(tmp_path / "x.py"), "arg", "--"]
    assert cmd[6:] == sandbox.site_dirs() and cmd[6:]


def _tree(tmp_path: Path, child_after: float, parent_sleep: float) -> list[str]:
    alive = (tmp_path / "alive.txt").as_posix()
    child = f"import pathlib, time; time.sleep({child_after}); pathlib.Path('{alive}').write_text('x')"
    parent = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep({parent_sleep})"
    )
    return [sys.executable, "-c", parent]


def _appears(path: Path, until: float) -> bool:
    while time.perf_counter() < until:
        if path.exists():
            return True
        time.sleep(0.05)
    return path.exists()


def test_run_tree_ends_the_tree_at_the_limit_and_after_a_normal_exit(tmp_path):
    env = sandbox.minimal_env(tmp_path)
    t0 = time.perf_counter()
    out = sandbox.run_tree(_tree(tmp_path, 5, 60), tmp_path, env, 2.0, tmp_path / "a.log")
    assert out.timed_out and time.perf_counter() - t0 < 4.5
    assert not _appears(tmp_path / "alive.txt", t0 + 7)
    t0 = time.perf_counter()
    out = sandbox.run_tree(_tree(tmp_path, 3, 0), tmp_path, env, 30.0, tmp_path / "b.log")
    assert out.returncode == 0 and time.perf_counter() - t0 < 3
    assert not _appears(tmp_path / "alive.txt", t0 + 5)  # the child left behind ended with the run


@pytest.mark.skipif(os.name != "nt", reason="the taskkill fallback is Windows only")
def test_taskkill_fallback_ends_the_tree_at_the_limit(tmp_path, monkeypatch):
    def no_job() -> None:
        raise OSError("no Job Object")

    monkeypatch.setattr(sandbox, "_WinJob", no_job)
    t0 = time.perf_counter()
    out = sandbox.run_tree(
        _tree(tmp_path, 5, 60), tmp_path, sandbox.minimal_env(tmp_path), 2.0, tmp_path / "c.log"
    )
    assert out.timed_out and time.perf_counter() - t0 < 5
    assert not _appears(tmp_path / "alive.txt", t0 + 7)
