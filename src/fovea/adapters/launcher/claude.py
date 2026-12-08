"""Launch Claude Code as a background session (`claude --bg`) with a pre-assigned session ID."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.contracts import LaunchResult, LaunchSpec

NAME = "bg"
TOOL = "claude"

Runner = Callable[..., ex.CommandResult]


def assign_native_id() -> str:
    return str(uuid.uuid4())


def argv(spec: LaunchSpec, kickoff: str) -> list[str]:
    args = ["claude", "--bg"]
    if spec.label:
        args += ["--name", spec.label]
    if spec.native_id:
        args += ["--session-id", spec.native_id]
    if spec.permission_mode and spec.permission_mode != "default":
        args += ["--permission-mode", spec.permission_mode]
    return [*args, kickoff]


def launch(spec: LaunchSpec, run: Runner = ex.run) -> LaunchResult:
    kickoff = Path(spec.kickoff_path).read_text(encoding="utf-8")
    try:
        res = run(argv(spec, kickoff), cwd=spec.worktree, env=ex.env_at(spec.worktree), timeout=120)
    except (OSError, TimeoutError) as exc:
        return LaunchResult(tool=TOOL, launched=False, launcher_name=NAME, native_id=spec.native_id, message=str(exc))
    if res.returncode != 0:
        hint = (
            f"`claude --bg` failed: {res.stderr.strip() or res.stdout.strip()}. If it mentioned workspace "
            f"trust, run `cd {spec.worktree} && claude` once to accept the trust dialog, then retry."
        )
        return LaunchResult(tool=TOOL, launched=False, launcher_name=NAME, native_id=spec.native_id, message=hint)
    return LaunchResult(
        tool=TOOL, launched=True, launcher_name=NAME, native_id=spec.native_id, message=res.stdout.strip()
    )
