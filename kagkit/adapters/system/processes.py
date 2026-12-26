"""A program that starts programs of its own: how to start it, how to end them all, and which they are.

A wrapper script leaves a child behind when it is ended alone.
"""

from __future__ import annotations

import os
import signal
import subprocess
from contextlib import suppress
from typing import Any

from kagkit.adapters.system.kind import windows_or_here
from kagkit.adapters.system.on_path import on_path


def own_group(windows: bool | None = None) -> dict[str, Any]:
    """The options of `Popen` under which a program and those it starts can be ended together."""
    if windows_or_here(windows):
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def end_with_children(process: subprocess.Popen[bytes]) -> None:
    """Ends a program that was started with `own_group`, and those it started."""
    if windows_or_here():
        if process.poll() is None and (taskkill := on_path("taskkill")):
            subprocess.run([taskkill, "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def started_with(pid: int) -> list[int]:
    """The processes of a program that was started with `own_group`, itself among them. Needs `psutil`."""
    import psutil

    if windows_or_here():  # a tree; `children` leaves out whoever is older than the program and kept its parent's id
        return [pid, *(child.pid for child in psutil.Process(pid).children(recursive=True))]
    return [each for each in psutil.pids() if _group(each) == pid]  # the process group it was started with


def _group(pid: int) -> int | None:
    try:
        return os.getpgid(pid)
    except OSError:  # it ended meanwhile
        return None


def changed_by_cmd(program: str, options: list[str], windows: bool | None = None) -> list[str]:
    """Those of the options that a .cmd or .bat file would not hand on as they are: cmd.exe reads its line once more."""
    if not windows_or_here(windows) or not program.lower().endswith((".cmd", ".bat")):
        return []
    return [option for option in options if any(sign in option for sign in '&|<>^%"\r\n')]
