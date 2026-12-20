"""A server a test starts is gone when the test ends, however it ends (#37).

The launcher here behaves like `uv run uvicorn …`: it starts the real server and waits on it.
Stopping only the launcher leaves the server holding its port (and, on Windows, its worktree).
"""

from __future__ import annotations

import contextlib
import os
import signal
import socket
import sys
import time
from collections.abc import Callable

import process_tree
import pytest
from process_tree import running

LAUNCHER = """
import subprocess, sys
server = "import socket, time; s = socket.socket(); s.bind(('127.0.0.1', %s)); s.listen(); time.sleep(120)"
subprocess.run([sys.executable, "-c", server % sys.argv[1]])
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _listening(port: int) -> bool:
    """For the start only: binding here could take the port before the server does."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
    except OSError:
        return False
    return True


def _held(port: int) -> bool:
    """Someone still has the port. Tried by binding: the server never accepts, so once its
    backlog is full a connection is refused as if nobody were there."""
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def _within(seconds: float, condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


@pytest.mark.parametrize("failing", [False, True], ids=["test passes", "test fails"])
def test_the_server_and_its_launcher_are_gone_when_the_block_ends(failing: bool) -> None:
    port = _free_port()
    # The base interpreter: a venv launcher on Windows would take its child down by itself.
    python = getattr(sys, "_base_executable", sys.executable)
    raised = pytest.raises(RuntimeError) if failing else contextlib.nullcontext()
    with raised, running([python, "-c", LAUNCHER, str(port)]):
        assert _within(20, lambda: _listening(port)), "the server never came up"
        if failing:
            raise RuntimeError("the test failed half-way")
    assert _within(10, lambda: not _held(port)), "a process still holds the test port"


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_a_process_already_waited_for_is_not_signalled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Once reaped, its pid (and so its group id) may already belong to another process."""
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(process_tree.os, "killpg", lambda pgid, sig: sent.append((pgid, sig)))
    with running([sys.executable, "-c", "pass"]) as process:
        assert process.wait(timeout=20) == 0
    assert sent == []


@pytest.mark.skipif(not hasattr(os, "waitid"), reason="needs os.waitid: POSIX, macOS from 3.13")
def test_the_group_is_signalled_only_while_its_leader_is_unreaped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unreaped, the leader's pid, and with it the group id, cannot go to another process."""
    killpg = os.killpg

    def only_while_unreaped(pgid: int, signum: int) -> None:
        os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)  # raises once reaped
        killpg(pgid, signum)

    monkeypatch.setattr(process_tree.os, "killpg", only_while_unreaped)
    with running([sys.executable, "-c", "import time; time.sleep(30)"]):
        pass


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="SIGCHLD is POSIX")
def test_a_process_reaped_by_someone_else_is_let_go() -> None:
    """With SIGCHLD ignored the kernel reaps the child itself; stopping must not fail on it."""
    before = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    try:
        with running([sys.executable, "-c", "pass"]):
            time.sleep(0.5)
    finally:
        signal.signal(signal.SIGCHLD, before)
