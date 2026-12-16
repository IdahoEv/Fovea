"""The shared test helpers hold up in the child processes pytest-xdist starts."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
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
