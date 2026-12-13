"""Shared launch flow: declare the pending launch, spawn the agent, then link the new session."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path

from fovea.adapters.launcher import claude as claude_launcher
from fovea.adapters.launcher import display as display_target
from fovea.adapters.launcher import opencode as opencode_launcher
from fovea.contracts import AgentSessionFacts, LaunchResult, LaunchSpec
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths

LAUNCHER_TOOLS = {
    "bg": "claude",
    "opencode": "opencode",
    "opencode-terminal": "opencode",
    "opencode-headless": "opencode",
}


@dataclass(frozen=True)
class LaunchOutcome:
    result: LaunchResult
    session_id: str = ""
    linked: bool = False


def tool_for_launcher(launcher: str) -> str:
    return LAUNCHER_TOOLS.get(launcher, "")


def launch_session(
    *,
    launcher: str,
    worktree: Path,
    kickoff_path: Path,
    label: str,
    env: LifecycleEnv,
    workstream_id: str = "",
    role: str = "",
    purpose: str = "",
    permission_mode: str = "plan",
) -> LaunchOutcome:
    """Write `<git-dir>/fovea-pending-launch.json` before spawning, so whichever of the session's own
    start hook / first `fovea prompt` or this function sees the native ID first links the session."""
    tool = tool_for_launcher(launcher)
    if not tool:
        none = LaunchResult(
            tool="",
            launched=False,
            launcher_name=launcher or "none",
            message=f"no launcher; start an agent in {worktree} and give it {kickoff_path}",
        )
        return LaunchOutcome(none)
    launch_id = secrets.token_hex(6)
    session_lc.prepare_launch(
        worktree, tool=tool, env=env, workstream_id=workstream_id, role=role, purpose=purpose, launch_id=launch_id
    )
    gitdir = paths.git_dir(worktree)
    log_path = str((gitdir or worktree) / f"fovea-launch-{launch_id}.log")
    native_id = opencode_launcher.assign_native_id() if tool == opencode_launcher.TOOL else ""
    spec = LaunchSpec(
        tool=tool,
        worktree=str(worktree),
        kickoff_path=str(kickoff_path),
        label=label,
        workstream_id=workstream_id,
        role=role,
        purpose=purpose,
        permission_mode=permission_mode,
        launch_id=launch_id,
        native_id=native_id,
        log_path=log_path,
        display=display_target.target_for(launcher),
    )
    result = (
        claude_launcher.launch(spec)
        if tool == "claude"
        else opencode_launcher.launch(spec, display_target.open)
    )
    if not result.launched:
        session_lc.discard_pending_launch(worktree, tool=tool, env=env)
        return LaunchOutcome(result)
    if not result.native_id:
        return LaunchOutcome(result)
    facts = AgentSessionFacts(tool=tool, native_id=result.native_id, cwd=str(worktree))
    started = session_lc.start_from_pending(facts, env=env)
    return LaunchOutcome(result, started.record["id"], bool(started.record.get("workstream_id")))
