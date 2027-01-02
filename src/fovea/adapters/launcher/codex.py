"""Build the Codex launch command; a display target runs it interactively."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fovea.contracts import DisplayResult, LaunchResult, LaunchSpec

NAME = "codex"
TOOL = "codex"

DisplayOpener = Callable[[LaunchSpec, list[str]], DisplayResult]


def argv(spec: LaunchSpec, kickoff: str) -> list[str]:
    # `--no-daemon` keeps hooks/tools inside the spawned terminal with a per-thread PID (ADR-0009 B9).
    return ["codex", "--no-daemon", kickoff]


def approval_rule() -> str:
    return (
        "Approval gates: this session is interactive. Present the full proposal in plain text, "
        "raise `[!]` with `fovea phase --attn --cause <cause> --request \"<what to approve>\"`, and end your turn. "
        "Never assume approval."
    )


def message(spec: LaunchSpec, kickoff: str) -> str:
    return f"{approval_rule()}\n\n{kickoff}"


def launch(spec: LaunchSpec, open_display: DisplayOpener) -> LaunchResult:
    kickoff = Path(spec.kickoff_path).read_text(encoding="utf-8")
    shown = open_display(spec, argv(spec, message(spec, kickoff)))
    return LaunchResult(
        tool=TOOL,
        launched=shown.launched,
        launcher_name=NAME,
        native_id=spec.native_id,
        pid=shown.pid,
        message=shown.message,
        artifacts=shown.artifacts,
        terminal=shown.terminal,
        created_space=shown.created_space,
    )
