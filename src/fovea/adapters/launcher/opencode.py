"""Launch OpenCode with `opencode run` on its shared server, detached from the calling shell."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fovea.contracts import LaunchResult, LaunchSpec

NAME = "opencode"
TOOL = "opencode"

Spawner = Callable[..., Any]


def argv(spec: LaunchSpec, kickoff: str) -> list[str]:
    args = ["opencode", "run"]
    if spec.label:
        args += ["--title", spec.label]
    return [*args, kickoff]


def launch(spec: LaunchSpec, spawn: Spawner = subprocess.Popen) -> LaunchResult:
    """Start the run and return at once; the session links itself by consuming the pending launch."""
    kickoff = Path(spec.kickoff_path).read_text(encoding="utf-8")
    log = Path(spec.log_path) if spec.log_path else Path(spec.worktree) / ".fovea-launch.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as out:
            proc = spawn(
                argv(spec, kickoff),
                cwd=spec.worktree,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as exc:
        return LaunchResult(tool=TOOL, launched=False, launcher_name=NAME, message=str(exc))
    return LaunchResult(
        tool=TOOL, launched=True, launcher_name=NAME, pid=getattr(proc, "pid", None), message=f"log: {log}"
    )
