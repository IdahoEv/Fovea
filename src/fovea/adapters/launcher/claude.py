"""Launch Claude Code as a background session (`claude --bg`), or interactively in a display.

No session ID is requested: `claude --bg` can hand the kickoff to a pre-warmed session that keeps its
own ID, so the session links itself from the pending launch when its SessionStart hook runs.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.contracts import DisplayResult, LaunchResult, LaunchSpec

NAME = "bg"
TOOL = "claude"

Runner = Callable[..., ex.CommandResult]
DisplayOpener = Callable[[LaunchSpec, list[str]], DisplayResult]


def argv(spec: LaunchSpec, kickoff: str, *, background: bool = True) -> list[str]:
    args = ["claude", "--bg"] if background else ["claude"]
    if spec.label:
        args += ["--name", spec.label]
    if spec.permission_mode and spec.permission_mode != "default":
        args += ["--permission-mode", spec.permission_mode]
    return [*args, kickoff]


def launch(spec: LaunchSpec, run: Runner = ex.run) -> LaunchResult:
    kickoff = Path(spec.kickoff_path).read_text(encoding="utf-8")
    try:
        res = run(argv(spec, kickoff), cwd=spec.worktree, env=ex.env_at(spec.worktree), timeout=120)
    except (OSError, TimeoutError) as exc:
        return LaunchResult(tool=TOOL, launched=False, launcher_name=NAME, message=str(exc))
    if res.returncode != 0:
        hint = (
            f"`claude --bg` failed: {res.stderr.strip() or res.stdout.strip()}. If it mentioned workspace "
            f"trust, run `cd {spec.worktree} && claude` once to accept the trust dialog, then retry."
        )
        return LaunchResult(tool=TOOL, launched=False, launcher_name=NAME, message=hint)
    return LaunchResult(tool=TOOL, launched=True, launcher_name=NAME, message=res.stdout.strip())


def launch_interactive(spec: LaunchSpec, open_display: DisplayOpener) -> LaunchResult:
    kickoff = Path(spec.kickoff_path).read_text(encoding="utf-8")
    shown = open_display(spec, argv(spec, kickoff, background=False))
    return LaunchResult(
        tool=TOOL,
        launched=shown.launched,
        launcher_name=spec.tool,
        pid=shown.pid,
        message=shown.message,
        artifacts=shown.artifacts,
        terminal=shown.terminal,
        created_space=shown.created_space,
    )
