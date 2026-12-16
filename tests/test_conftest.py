"""The shared test helpers hold up in the child processes pytest-xdist starts."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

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
