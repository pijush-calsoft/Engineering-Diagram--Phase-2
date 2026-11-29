"""Process control for block 5's sandbox: a minimal environment and a time limit on the whole process
tree (docs/security/r1-security-review.md findings 4 and 6; OD-21 no containers; OD-58 time limits).

- ``minimal_env``: the runner gets only what Python and CadQuery/OCP need, not the server's
  environment, so no API key or ``EDP_*`` setting reaches generated code. Home and temporary folders
  point at the run's own folder.
- ``site_dirs`` and ``python_cmd``: the runner starts as ``python -I -S`` and adds only the
  interpreter's site-packages folders to its path. Without ``site``, ``.pth`` files are not read,
  so the workspace's editable platform packages (``edp_gateway`` and the rest) are not importable.
- ``run_tree``: starts a process in its own Windows Job Object (``KILL_ON_JOB_CLOSE``) or POSIX
  process group, waits at most the time limit, then ends every process in it, whether the limit
  was hit or not, so nothing the script started outlives the run. Output goes to a file, never a
  pipe, so no child that inherited a handle can keep the caller waiting. Where a Job Object cannot
  be made, ``taskkill /T /F`` is the fallback; it finds children through the runner's process id,
  so it misses a child whose parent has already ended.
"""

import ctypes
import os
import signal
import subprocess
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Variables passed through from the server's environment on Windows: system locations and processor
# facts Python's standard library reads (``platform``), nothing secret.
_WINDOWS_PASS = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS")


def site_dirs() -> list[str]:
    """The interpreter's site-packages folders (where CadQuery and OCP are installed)."""
    paths = sysconfig.get_paths()
    return sorted({paths["purelib"], paths["platlib"]})


def python_cmd(script: Path, *args: str) -> list[str]:
    """``python -I -S script args... -- site-dirs...``: isolated mode, no ``site`` (see the module doc)."""
    return [sys.executable, "-I", "-S", str(script), *args, "--", *site_dirs()]


def minimal_env(home: Path) -> dict[str, str]:
    """The environment for a sandbox process: interpreter on PATH, home and temp in ``home``."""
    exe_dirs = [os.path.dirname(sys.executable), sys.base_prefix]
    env = {"TEMP": str(home), "TMP": str(home), "TMPDIR": str(home), "HOME": str(home)}
    if os.name == "nt":
        env.update({k: os.environ[k] for k in _WINDOWS_PASS if k in os.environ})
        env["USERPROFILE"] = str(home)  # Path.home() fails without it (ezdxf, imported by CadQuery)
        env["PATH"] = os.pathsep.join(dict.fromkeys(exe_dirs))
    else:
        env["PATH"] = os.pathsep.join([*dict.fromkeys(exe_dirs), "/usr/bin", "/bin"])
        env["LANG"] = "C.UTF-8"
    return env


@dataclass
class Outcome:
    returncode: int | None  # None: the time limit was hit
    seconds_limit: float

    @property
    def timed_out(self) -> bool:
        return self.returncode is None


def run_tree(cmd: list[str], cwd: Path, env: dict[str, str], timeout: float, log: Path) -> Outcome:
    """Run ``cmd`` with a time limit on its whole process tree; stdout and stderr go to ``log``."""
    tree = _JobTree() if os.name == "nt" else _GroupTree()
    with open(log, "wb") as out:
        proc = tree.start(cmd, cwd, env, out)
        try:
            code: int | None = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            tree.kill(proc)  # also on a normal exit: children the script left behind end here
        if code is None:
            proc.wait(timeout=30)  # the runner itself, already killed; no pipes to drain
    return Outcome(code, timeout)


class _GroupTree:
    """POSIX: the runner leads a new session and process group; the kill reaches the group."""

    def start(self, cmd: list[str], cwd: Path, env: dict[str, str], out: Any) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True
        )

    def kill(self, proc: subprocess.Popen[bytes]) -> None:
        if sys.platform == "win32":  # not used there (_JobTree); keeps the POSIX calls type-checked
            proc.kill()
            return
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the group id is the runner's pid (new session)
        except (ProcessLookupError, PermissionError):
            pass  # the group is already gone


class _JobTree:
    """Windows: the runner starts suspended, joins a Job Object, then resumes; ending the job ends all."""

    def __init__(self) -> None:
        self.job: Any = None
        try:
            self.job = _WinJob()
        except OSError:
            self.job = None  # fall back to taskkill /T

    def start(self, cmd: list[str], cwd: Path, env: dict[str, str], out: Any) -> subprocess.Popen[bytes]:
        flags = _CREATE_SUSPENDED if self.job else 0
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out, creationflags=flags
        )
        if self.job:
            try:
                self.job.adopt_and_resume(proc.pid)
            except OSError:  # e.g. a parent job that refuses nesting: start again, taskkill fallback
                proc.kill()
                proc.wait()
                self.job.close()
                self.job = None
                return self.start(cmd, cwd, env, out)
        return proc

    def kill(self, proc: subprocess.Popen[bytes]) -> None:
        if self.job:
            self.job.terminate()
            self.job.close()
            return
        taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
        subprocess.run(
            [str(taskkill), "/T", "/F", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        if proc.poll() is None:
            proc.kill()


_CREATE_SUSPENDED = 0x00000004
_JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400  # no error dialog holds a crashed process
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_SUSPEND_RESUME = 0x0800


class _WinJob:
    """A Job Object through ctypes: every process in it ends when the job is terminated or closed."""

    handle: Any = None
    _k32: Any
    _ntdll: Any

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Job Objects are Windows only")
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _fields_ = [
                (n, ctypes.c_ulonglong)
                for n in ("Read", "Write", "Other", "ReadTransfer", "WriteTransfer", "OtherTransfer")
            ]

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._ntdll = ctypes.WinDLL("ntdll")
        self._ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
        self._k32 = k32
        self.handle = k32.CreateJobObjectW(None, None)
        if not self.handle:
            raise self._error()
        info = ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | _JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        )
        ok = k32.SetInformationJobObject(
            self.handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not ok:
            err = self._error()
            self.close()
            raise err

    @staticmethod
    def _error() -> OSError:
        if sys.platform != "win32":
            return OSError("Job Objects are Windows only")
        return ctypes.WinError(ctypes.get_last_error())

    def adopt_and_resume(self, pid: int) -> None:
        """Put a suspended process in the job, then let it run: it cannot start a child outside the job."""
        access = _PROCESS_TERMINATE | _PROCESS_SET_QUOTA | _PROCESS_SUSPEND_RESUME
        proc = self._k32.OpenProcess(access, False, pid)
        if not proc:
            raise self._error()
        try:
            if not self._k32.AssignProcessToJobObject(self.handle, proc):
                raise self._error()
            status = self._ntdll.NtResumeProcess(proc)
            if status != 0:
                raise OSError(f"NtResumeProcess failed with status {status & 0xFFFFFFFF:#x}")
        finally:
            self._k32.CloseHandle(proc)

    def terminate(self) -> None:
        if self.handle:
            self._k32.TerminateJobObject(self.handle, 1)

    def close(self) -> None:
        if self.handle:
            self._k32.CloseHandle(self.handle)  # KILL_ON_JOB_CLOSE: anything still in it ends
            self.handle = None
