"""Build the OpenCode launch command under a Fovea-chosen session ID; a display target runs it."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from pathlib import Path

from fovea.contracts import INTERACTIVE_DISPLAYS, DisplayResult, LaunchResult, LaunchSpec

NAME = "opencode"
TOOL = "opencode"

DisplayOpener = Callable[[LaunchSpec, list[str]], DisplayResult]


def assign_native_id() -> str:
    return f"ses_fovea{secrets.token_hex(9)}"


def argv(spec: LaunchSpec, kickoff: str) -> list[str]:
    if spec.display in INTERACTIVE_DISPLAYS:
        args = ["opencode"]
        if spec.native_id:
            args += ["--session", spec.native_id]
        return [*args, "--prompt", kickoff]
    args = ["opencode", "run"]
    if spec.native_id:
        args += ["--session", spec.native_id]
    if spec.label:
        args += ["--title", spec.label]
    return [*args, kickoff]


def approval_rule(spec: LaunchSpec) -> str:
    if spec.display in INTERACTIVE_DISPLAYS:
        return (
            "Approval gates: this session is interactive. Use the `question` tool with the full proposal "
            "and wait for its answer; a cancelled question is never approval."
        )
    return (
        "Approval gates: this session is headless. Do not use the `question` tool; present what needs approval, "
        "raise `[!]` with `fovea phase --attn --cause <cause> --request \"<what to approve>\"`, and end your turn. "
        "Approval arrives as your next message."
    )


def message(spec: LaunchSpec, kickoff: str) -> str:
    """The kickoff, told its own session ID and whether its approval gates can block interactively."""
    identity = ""
    if spec.native_id:
        sid = f"{TOOL}-{spec.native_id}"
        command = f"{spec.fovea_command} prompt kickoff --session {sid}"
        identity = f"Your Fovea session ID is `{sid}`: run step 1 as `{command}`.\n"
    return f"{identity}{approval_rule(spec)}\n\n{kickoff}"


def launch(spec: LaunchSpec, open_display: DisplayOpener) -> LaunchResult:
    """Give the command to the selected display target; `commands.launch` links the assigned ID."""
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
