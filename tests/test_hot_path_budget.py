"""Hot-path budget gate (ADR-0002), timed through the installed console script so PATH
resolution and `#!` hops count. Opt-in: FOVEA_BENCH=1 on a machine with `fovea` installed."""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import time
from pathlib import Path

import pytest

from fovea.install import shims

RUNS = 30
BUDGETS = [
    pytest.param(("fovea-hook", "Notification"), 100.0, id="fovea-hook"),
]

pytestmark = pytest.mark.skipif(
    os.environ.get("FOVEA_BENCH") != "1", reason="set FOVEA_BENCH=1 to run the budget gate"
)


def p50_ms(argv: list[str], payload: str, env: dict[str, str]) -> float:
    samples: list[float] = []
    for _ in range(RUNS):
        start = time.perf_counter()
        done = subprocess.run(
            argv, input=payload, env=env, capture_output=True, text=True, check=True
        )
        samples.append((time.perf_counter() - start) * 1000)
        # fovea-hook exits 0 on failure too; stderr is the only sign the timing skipped the real handler.
        assert not done.stderr, f"{' '.join(argv)} failed: {done.stderr.strip()}"
    return statistics.median(samples)


@pytest.mark.parametrize(("command", "budget_ms"), BUDGETS)
def test_installed_entry_point_meets_p50_budget(
    command: tuple[str, ...], budget_ms: float, tmp_path: Path
) -> None:
    resolved = shutil.which(command[0], path=shims.installed_search_path(os.environ))
    assert resolved, f"{command[0]} is not on PATH; run `uv tool install --editable <clone>`"
    assert not shims.is_shim(resolved), f"{resolved} is a version-manager shim"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
    }
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    payload = json.dumps(
        {
            "session_id": "bench-session",
            "cwd": str(repo),
            "hook_event_name": "Notification",
            "notification_type": "idle_prompt",
            "message": "Claude is waiting for your input",
        }
    )
    measured = p50_ms([resolved, *command[1:]], payload, env)
    assert measured <= budget_ms, (
        f"{' '.join(command)}: p50 {measured:.1f} ms > {budget_ms:.0f} ms budget"
    )
