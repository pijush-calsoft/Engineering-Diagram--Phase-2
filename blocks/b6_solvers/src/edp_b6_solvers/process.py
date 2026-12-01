"""Run a solver process with a wall-clock limit that holds for the whole process tree.

``subprocess.run(..., timeout=...)`` kills only the process it started. Code_Aster runs through
``cmd /c run_aster.bat`` (Windows), which starts Python, which starts the solver: killing ``cmd``
leaves them running, and on Windows ``subprocess.run`` then waits for them to close the output
pipes, so the timeout is not kept (measured 2026-11-30: a 2 s limit on ``cmd /c`` around a 15 s
child returned after 15 s). Here the process gets its own process group and, on timeout, the
whole tree is killed (``taskkill /T /F`` on Windows, the process group on POSIX) before the pipes
are read.
"""

import os
import signal
import subprocess
import sys
from pathlib import Path


def run_tree(
    cmd: list[str], *, cwd: Path, env: dict[str, str] | None, timeout: float, encoding: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Like ``subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)``,
    but a timeout kills every process the command started and raises ``subprocess.TimeoutExpired``."""
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    with subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding=encoding,
        errors="replace" if encoding else None,
        **kwargs,
    ) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            out, err = proc.communicate()
            raise subprocess.TimeoutExpired(cmd, timeout, output=out, stderr=err) from None
        except BaseException:
            kill_tree(proc)
            raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill ``proc`` and every process it started."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    proc.kill()
