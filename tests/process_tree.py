"""Start a child process for a test or smoke script, and stop it and all it started after.

`uv run` and a launcher that is killed outright do not stop the child they started: a server left
behind keeps its port and, on Windows, locks its worktree long after the test is gone.

What it cannot reach: on Windows, the children of a launcher that already exited (nothing links
them to it any more; a Job Object would); on POSIX, a descendant that started its own session;
and anywhere, what is left of a process the block itself already waited for (its number may
belong to another process by then).
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

WINDOWS = sys.platform == "win32"


@contextmanager
def running(command: list[str], **popen: Any) -> Iterator[subprocess.Popen]:
    """`command` running for the length of the block, however the block ends."""
    process = subprocess.Popen(command, start_new_session=not WINDOWS, **popen)
    try:
        yield process
    finally:
        stop(process)


def stop(process: subprocess.Popen, timeout: float = 10) -> None:
    """Stop the process and its descendants. One the caller already waited for is left alone:
    its number may belong to another process by now."""
    if process.returncode is not None:
        return
    if WINDOWS:
        if process.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
        process.wait(timeout=timeout)
        return
    # Its own session (start_new_session), so the group is the process and all it started.
    # Until the leader is reaped, its pid, and with it the group id, cannot go to anyone else.
    _signal_group(process.pid, signal.SIGTERM)
    if _wait_unreaped(process, timeout):
        _signal_group(process.pid, signal.SIGKILL)  # what ignored SIGTERM or outlived the leader
    process.wait(timeout=timeout)


def _wait_unreaped(process: subprocess.Popen, timeout: float) -> bool:
    """Wait up to `timeout` for the leader to exit, leaving it unreaped. False when its pid is no
    longer ours to signal: something else reaped it (SIGCHLD ignored)."""
    if not hasattr(os, "waitid"):  # macOS before Python 3.13
        # ponytail: this wait reaps the leader, so the closing SIGKILL could reach a group id
        # handed on in that instant; Python 3.13 has os.waitid on macOS too.
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass
        return True
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                return True
        except ChildProcessError:
            return False
        time.sleep(0.05)
    return True


def _signal_group(pgid: int, signum: int) -> None:
    try:
        os.killpg(pgid, signum)
    except ProcessLookupError:
        pass
