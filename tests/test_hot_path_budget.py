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
    pytest.param(("fovea", "statusline"), 100.0, id="fovea-statusline"),
]

STATUSLINE_INPUT = Path(__file__).parent / "fixtures" / "statusline" / "claude-input.json"
HOOK_PAYLOAD = {
    "session_id": "bench-session",
    "hook_event_name": "Notification",
    "notification_type": "idle_prompt",
    "message": "Claude is waiting for your input",
}

pytestmark = pytest.mark.skipif(
    os.environ.get("FOVEA_BENCH") != "1", reason="set FOVEA_BENCH=1 to run the budget gate"
)


def _workstream(repo: Path, root: Path) -> None:
    """The statusline's full path: session record, index entry, workstream record and a repository."""
    now = "2026-12-12T10:00:00Z"
    record = {
        "schema_version": 0, "id": "ws-0123456789ab", "slug": "bench", "branch": "main",
        "tickets": [], "prs": [], "reviews": [], "stage": "wip",
        "stage_updated_at": now, "updated_at": now,
    }
    (repo / ".workstream.json").write_text(json.dumps(record), encoding="utf-8")
    native_id = json.loads(STATUSLINE_INPUT.read_text(encoding="utf-8"))["session_id"]
    session = {
        "schema_version": 0, "id": f"claude-{native_id}", "tool": "claude", "native_id": native_id,
        "state": "open", "workstream_id": record["id"], "started_at": now, "updated_at": now,
    }
    (root / "sessions").mkdir(parents=True)
    (root / "sessions" / f"claude-{native_id}.json").write_text(json.dumps(session), encoding="utf-8")
    (root / "open").mkdir()
    (root / "open" / "ws-0123456789ab.json").write_text(
        json.dumps({"schema_version": 0, "id": record["id"], "path": str(repo), "updated_at": now}),
        encoding="utf-8",
    )


def p50_ms(argv: list[str], payload: str, env: dict[str, str], expect: str = "") -> float:
    samples: list[float] = []
    for _ in range(RUNS):
        start = time.perf_counter()
        done = subprocess.run(
            argv, input=payload, env=env, capture_output=True, text=True, check=True
        )
        samples.append((time.perf_counter() - start) * 1000)
        # fovea-hook exits 0 on failure too; stderr is the only sign the timing skipped the real handler.
        assert not done.stderr, f"{' '.join(argv)} failed: {done.stderr.strip()}"
        # statusline reports failure on stdout, so only the fixture's content shows it rendered.
        assert expect in done.stdout, f"{' '.join(argv)} did not render: {done.stdout.strip()}"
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
    payload = json.dumps(HOOK_PAYLOAD | {"cwd": str(repo)})
    expect = ""
    if command[1] == "statusline":
        expect = "bench"
        _workstream(repo, tmp_path / "state" / "fovea")
        captured = json.loads(STATUSLINE_INPUT.read_text(encoding="utf-8"))
        captured["workspace"]["current_dir"] = captured["cwd"] = str(repo)
        payload = json.dumps(captured)
    measured = p50_ms([resolved, *command[1:]], payload, env, expect)
    assert measured <= budget_ms, (
        f"{' '.join(command)}: p50 {measured:.1f} ms > {budget_ms:.0f} ms budget"
    )
