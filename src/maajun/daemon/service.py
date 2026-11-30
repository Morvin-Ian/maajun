from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

STOP_TIMEOUT = 30.0
POLL = 0.2
# How long a terminated process gets to actually disappear on Windows.
TERMINATE_GRACE = 5.0

WINDOWS = sys.platform == "win32"

# Windows has no SIGTERM to deliver: os.kill() with it calls TerminateProcess,
# which is a hard kill. The daemon watches for this file instead and treats it
# the way it treats SIGTERM on Unix.
STOP_FILE = "watch.stop"

# For telling whether a pid is alive without signalling it: os.kill(pid, 0)
# on Windows is not a probe, signal 0 there is CTRL_C_EVENT.
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5
WAIT_TIMEOUT = 0x102

# Rotated at startup past this size: one file written for months on a VPS
# fills the disk, and nobody is watching it to notice.
MAX_LOG_BYTES = 5 * 1024 * 1024


@dataclass
class Running:
    """A daemon that is currently up."""

    pid: int
    log_file: Path


def state_dir(workdir: str | Path) -> Path:
    return Path(workdir).expanduser()


def pid_file(workdir: str | Path) -> Path:
    return state_dir(workdir) / "watch.pid"


def log_file(workdir: str | Path) -> Path:
    return state_dir(workdir) / "watch.log"


def stop_file(workdir: str | Path) -> Path:
    return state_dir(workdir) / STOP_FILE


def stop_requested(workdir: str | Path) -> bool:
    return stop_file(workdir).exists()


def clear_stop(workdir: str | Path) -> None:
    stop_file(workdir).unlink(missing_ok=True)


def alive(pid: int) -> bool:
    """Whether a process exists and we may signal it."""
    if WINDOWS:
        return alive_on_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def alive_on_windows(pid: int) -> bool:
    """Whether the process has not finished exiting.

    Waited on, not judged by its exit code: TerminateProcess sets the code
    at once but returns before the process is gone, and reading the code
    reported a daemon stopped while it was still on its way out.
    """
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid
    )
    if not handle:
        if ctypes.get_last_error() != ERROR_ACCESS_DENIED:
            return False  # ERROR_INVALID_PARAMETER: there is no such pid
        # Not ours to wait on; the exit code is the most there is to read.
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # A process we may not open at all is still a process.
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
                return True
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def running(workdir: str | Path) -> Running | None:
    """The daemon started from this workdir, or None.

    A stale pid file is cleaned up rather than reported: a machine that lost
    power mid-run would otherwise refuse to start again.
    """
    path = pid_file(workdir)
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if not alive(pid):
        path.unlink(missing_ok=True)
        return None
    return Running(pid=pid, log_file=log_file(workdir))


def write_pid(workdir: str | Path, pid: int) -> None:
    path = pid_file(workdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pid}\n", encoding="utf-8")


def clear_pid(workdir: str | Path) -> None:
    pid_file(workdir).unlink(missing_ok=True)


def rotate(path: Path) -> None:
    """Keep one previous log, so a long-running daemon cannot fill the disk."""
    try:
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.replace(path.with_suffix(path.suffix + ".1"))
    except OSError:
        pass


def detach_options() -> dict:
    """How to cut the daemon loose from the terminal that started it.

    A new session on Unix. On Windows, a process group of its own and a hidden
    console of its own: closing the window that ran `maajun watch` then ends
    neither, and the git and docker commands it runs share that hidden console
    instead of each flashing up a window. Breaking away from the job matters
    where the terminal kills its whole job on exit.
    """
    if not WINDOWS:
        return {"start_new_session": True}
    return {
        "creationflags": (
            subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW
            | subprocess.CREATE_BREAKAWAY_FROM_JOB
        ),
    }


def daemon_env() -> dict[str, str]:
    """The daemon's environment: UTF-8 output whatever the host's locale.

    Its stdout is a log file, which Windows would otherwise write in the ANSI
    code page, and the first non-ASCII character printed to it would raise.
    """
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def start(workdir: str | Path, args: list[str]) -> Running:
    """Launch `maajun watch` detached, and return the process it started.

    Detached, so closing the terminal or ending an SSH login does not take the
    daemon with it. Output goes to the log file because there is no terminal
    to write to any more.
    """
    directory = state_dir(workdir)
    directory.mkdir(parents=True, exist_ok=True)
    clear_stop(workdir)
    destination = log_file(workdir)
    rotate(destination)
    handle = open(destination, "a", buffering=1, encoding="utf-8")
    command = [sys.executable, "-m", "maajun.cli", "watch", "--foreground", *args]
    options = detach_options()
    try:
        handle.write(f"\n--- maajun watch started {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
        handle.flush()
        launch = dict(
            stdout=handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=str(Path.cwd()),
            env=daemon_env(),
        )
        try:
            process = subprocess.Popen(command, **launch, **options)
        except OSError:
            if not WINDOWS:
                raise
            # The job this terminal runs in does not allow breakaway.
            options["creationflags"] &= ~subprocess.CREATE_BREAKAWAY_FROM_JOB
            process = subprocess.Popen(command, **launch, **options)
    finally:
        handle.close()
    write_pid(workdir, process.pid)
    return Running(pid=process.pid, log_file=destination)


def stop(workdir: str | Path, *, timeout: float = STOP_TIMEOUT) -> int | None:
    """Ask the daemon to finish the incident it is on, then exit.

    SIGTERM on Unix, which the loop already handles gracefully — a kill
    mid-push could leave a half-created branch. Windows has no SIGTERM, so the
    stop file asks the same thing there; a daemon still up at the deadline is
    then terminated, since Windows offers nothing gentler.
    Returns the pid stopped, or None.
    """
    current = running(workdir)
    if current is None:
        return None
    if WINDOWS:
        stop_file(workdir).write_text("stop\n", encoding="utf-8")
    else:
        try:
            os.kill(current.pid, signal.SIGTERM)
        except OSError:
            clear_pid(workdir)
            return current.pid
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not alive(current.pid):
            break
        time.sleep(POLL)
    if WINDOWS and alive(current.pid):
        try:
            os.kill(current.pid, signal.SIGTERM)
        except OSError:
            pass
        # TerminateProcess returns before the process is gone; reporting it
        # stopped any sooner would let a new `watch` start beside it.
        gone_by = time.monotonic() + TERMINATE_GRACE
        while alive(current.pid) and time.monotonic() < gone_by:
            time.sleep(POLL)
    clear_pid(workdir)
    clear_stop(workdir)
    return current.pid


def follow_command(path: Path) -> str:
    """The command that follows the daemon's log, for this platform's shell."""
    if WINDOWS:
        return f'Get-Content -Wait -Tail 20 "{path}"'
    return f"tail -f {path}"


def tail(path: Path, lines: int = 20) -> str:
    """The last few lines of the daemon's log, for `maajun watch --status`."""
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])
