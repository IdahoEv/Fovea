"""The shared test helpers hold up in the child processes pytest-xdist starts."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import conftest

# Run in a fresh interpreter: prints its own SYSTEM_PATH, then that of a child inheriting its environment.
PROBE = """
import subprocess, sys, conftest
print(conftest.SYSTEM_PATH, flush=True)
subprocess.run([sys.executable, "-c", "import conftest; print(conftest.SYSTEM_PATH)"], check=True)
"""


def test_system_path_survives_an_inherited_environment() -> None:
    env = {k: v for k, v in os.environ.items() if k != "FOVEA_TEST_GIT_DIR"}
    env["PATH"] = os.pathsep.join(["/usr/bin", "/bin"])
    probe = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=Path(__file__).parent, env=env,
        check=True, capture_output=True, text=True,
    )
    parent, child = probe.stdout.splitlines()
    assert child == parent


def test_run_cli_reports_a_failed_exit_message(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`start` raises SystemExit carrying the error text; a spawned run exits 1 and prints it."""
    def failing_main(argv: list[str]) -> int:
        raise SystemExit("error: no such workstream")

    monkeypatch.setattr(conftest.cli, "main", failing_main)
    res = conftest.run_cli(["start"], cwd=tmp_path, env={})
    assert res.returncode == 1
    assert "error: no such workstream" in res.stderr


def test_run_cli_bounds_a_hung_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The spawned helpers this replaces timed out at 120s; the in-process call keeps a bound."""
    def hung_main(argv: list[str]) -> int:
        time.sleep(30)

    monkeypatch.setattr(conftest.cli, "main", hung_main)
    with pytest.raises(subprocess.TimeoutExpired):
        conftest.run_cli(["sync"], cwd=tmp_path, env={}, timeout=0.5)


def test_run_cli_timeout_leaves_later_streams_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An abandoned worker waking after a timeout must not clobber a later test's streams — not
    by swapping late after a timeout that fired before its entry, nor by restoring its redirect."""
    class LateStart(threading.Thread):
        def run(self) -> None:
            time.sleep(0.1)  # the timeout fires before the worker reaches its stream swap
            super().run()

    def slow_main(argv: list[str]) -> int:
        time.sleep(0.3)
        return 0

    monkeypatch.setattr(threading, "Thread", LateStart)
    monkeypatch.setattr(conftest.cli, "main", slow_main)
    with pytest.raises(subprocess.TimeoutExpired):
        conftest.run_cli(["sync"], cwd=tmp_path, env={}, timeout=0)
    later = io.StringIO()
    monkeypatch.setattr(sys, "stdout", later)
    time.sleep(0.2)
    assert sys.stdout is later  # mid-run: the worker must not hold its swap over a later stream
    time.sleep(0.4)  # let the abandoned worker wake and try to restore its redirect
    assert sys.stdout is later


def test_run_cli_surfaces_a_base_exception(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A BaseException the CLI raises reaches the test, not a KeyError from the result box."""
    class Interrupt(BaseException):
        pass

    def interrupted_main(argv: list[str]) -> int:
        raise Interrupt

    monkeypatch.setattr(conftest.cli, "main", interrupted_main)
    with pytest.raises(Interrupt):
        conftest.run_cli(["sync"], cwd=tmp_path, env={})


def test_real_git_dir_is_remembered_once_path_is_edited(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fakes the macOS shim, so the behavior is also checked on Linux."""
    monkeypatch.setenv("FOVEA_TEST_GIT_DIR", "")
    monkeypatch.delenv("FOVEA_TEST_GIT_DIR")
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setattr(sys, "platform", "darwin")
    on_path = iter(["/usr/bin/git", "/toolchain/bin/git"])
    monkeypatch.setattr(shutil, "which", lambda _: next(on_path))
    found = subprocess.CompletedProcess([], 0, stdout="/toolchain/bin/git\n")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: found)
    assert [conftest._real_git_dir(), conftest._real_git_dir()] == ["/toolchain/bin"] * 2
