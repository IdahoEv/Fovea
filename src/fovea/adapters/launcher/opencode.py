"""Launch OpenCode with `opencode run` on its shared server, detached from the calling shell, under a session ID
chosen here (`--session` creates it) so Fovea links the session without waiting for it."""

from __future__ import annotations

import secrets
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex
from fovea.contracts import LaunchResult, LaunchSpec

NAME = "opencode"
TOOL = "opencode"

Spawner = Callable[..., Any]


def assign_native_id() -> str:
    return f"ses_fovea{secrets.token_hex(9)}"


def argv(spec: LaunchSpec, kickoff: str) -> list[str]:
    args = ["opencode", "run"]
    if spec.native_id:
        args += ["--session", spec.native_id]
    if spec.label:
        args += ["--title", spec.label]
    return [*args, kickoff]


def message(spec: LaunchSpec, kickoff: str) -> str:
    """The kickoff, told its own session ID: several open sessions in one worktree make the ID ambiguous."""
    if not spec.native_id:
        return kickoff
    sid = f"{TOOL}-{spec.native_id}"
    return f"Your Fovea session ID is `{sid}`: run step 1 as `fovea prompt kickoff --session {sid}`.\n\n{kickoff}"


def launch(spec: LaunchSpec, spawn: Spawner = subprocess.Popen) -> LaunchResult:
    """Start the run and return at once; `commands.launch` links the session by its assigned ID."""
    kickoff = Path(spec.kickoff_path).read_text(encoding="utf-8")
    log = Path(spec.log_path) if spec.log_path else Path(spec.worktree) / ".fovea-launch.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as out:
            proc = spawn(
                argv(spec, message(spec, kickoff)),
                cwd=spec.worktree,
                env=ex.env_at(spec.worktree),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as exc:
        return LaunchResult(tool=TOOL, launched=False, launcher_name=NAME, native_id=spec.native_id, message=str(exc))
    return LaunchResult(
        tool=TOOL, launched=True, launcher_name=NAME, native_id=spec.native_id, pid=getattr(proc, "pid", None),
        message=f"log: {log}",
    )
