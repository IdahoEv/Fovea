"""Shared launch flow: declare the pending launch, spawn the agent, then link the new session."""

from __future__ import annotations

import os
import secrets
import shlex
import time
from dataclasses import dataclass, replace
from pathlib import Path

from fovea.adapters.agent import opencode as opencode_agent
from fovea.adapters.launcher import agy as agy_launcher
from fovea.adapters.launcher import claude as claude_launcher
from fovea.adapters.launcher import codex as codex_launcher
from fovea.adapters.launcher import display as display_target
from fovea.adapters.launcher import herdr_core
from fovea.adapters.launcher import opencode as opencode_launcher
from fovea.adapters.ui import herdr
from fovea.adapters.worktree import git
from fovea.contracts import (
    DISPLAY_CORE,
    INTERACTIVE_DISPLAYS,
    AgentSessionFacts,
    LaunchResult,
    LaunchSpec,
)
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import explain_key

LAUNCHER_TOOLS = {
    "bg": "claude",
    display_target.CLAUDE_INTERACTIVE: "claude",
    "opencode": "opencode",
    "opencode-terminal": "opencode",
    "opencode-headless": "opencode",
    "codex": "codex",
    "codex-herdr": "codex",
    "codex-terminal": "codex",
    "agy": "agy",
    "agy-herdr": "agy",
    "agy-terminal": "agy",
}
LAUNCHER_CHOICES = ("", *(n for n in LAUNCHER_TOOLS if n != display_target.CLAUDE_INTERACTIVE), "none")


@dataclass(frozen=True)
class LaunchOutcome:
    result: LaunchResult
    session_id: str = ""
    linked: bool = False


TAB_SESSION_WAIT_SECONDS = 20.0


def tool_for_launcher(launcher: str) -> str:
    return LAUNCHER_TOOLS.get(launcher, "")


def shell_cd_command(prefix: str, worktree: Path, command: str) -> str:
    target = str(worktree)
    if any(char in target for char in "'\\") or any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in target):
        # The line is pasted into the owner's shell, whose quoting rules may not be POSIX sh's;
        # print the command without a quoted cd for paths no shell quotes the same way.
        note = "" if any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in target) else f"  # in {target}"
        return f"{prefix}{command}{note}"
    return f"{prefix}cd {shlex.quote(target)} && {command}"


def resume_line(worktree: Path, native_id: str) -> str:
    return shell_cd_command("open=", worktree, opencode_agent.resume_command(native_id))


def _session_visible(worktree: Path, native_id: str) -> bool:
    """Whether OpenCode listed the session within the wait: a tab that never starts its TUI must not link."""
    deadline = time.monotonic() + TAB_SESSION_WAIT_SECONDS
    while True:
        # A hung shared server must not stretch the wait past its budget, so each list call gets
        # only what is left of it.
        remaining = deadline - time.monotonic()
        listed = opencode_agent.listed_native_ids(
            str(worktree), timeout=max(0.5, min(remaining, 30.0))
        ) or []
        if native_id in listed:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)


def _drop_artifacts(result: LaunchResult) -> None:
    for path in result.artifacts:
        Path(path).unlink(missing_ok=True)


def _confirmed(spec: LaunchSpec, result: LaunchResult) -> LaunchResult:
    if spec.display not in INTERACTIVE_DISPLAYS or not result.launched or not result.native_id:
        _drop_artifacts(result)
        return result
    if _session_visible(Path(spec.worktree), result.native_id):
        return result
    _drop_artifacts(result)
    where = "herdr terminal started" if result.terminal else "terminal tab opened"
    return replace(
        result,
        launched=False,
        message=f"the {where} but the session did not start; rerun the open= command",
    )


def _herdr_answers(errors: list[str]) -> bool:
    try:
        herdr.require_core_id()
    except herdr.HerdrError as exc:
        errors.append(str(exc))
        return False
    return True


def claude_default(launcher: str) -> str:
    return display_target.claude_default(
        launcher, herdr_running=lambda: _herdr_answers([]), window_open=herdr_core.window_open
    )


def configured_launcher(ctx: SettingsContext, calling_tool: str) -> str:
    """`launch.launcher` for this caller, with Claude Code's built-in default made herdr-aware."""
    ctx = replace(ctx, calling_tool=calling_tool)
    setting, _ = explain_key("launch.launcher", ctx)
    launcher = str(setting.value) if setting else "none"
    if setting and setting.layer == "D" and calling_tool.strip().lower() == "claude":
        return claude_default(launcher)
    return launcher


def _with_space(spec: LaunchSpec) -> LaunchSpec:
    """The herdr space a core terminal belongs in: the project's own, or its main checkout's."""
    try:
        main = git.main_worktree(spec.worktree)
        # A bare layout's main checkout is named for its branch, which every project shares.
        project = git.repo_slug(main).rsplit("/", 1)[-1] or (
            Path(main).parent if git.is_bare_layout(main) else Path(main)
        ).name
    except git.GitError:
        main, project = spec.worktree, Path(spec.worktree).name
    # In a bare-repository layout, apps open the project folder that holds the checkouts.
    parent = Path(main).parent
    bare = [str(parent)] if (parent / ".git").is_dir() or (parent / ".bare").is_dir() else []
    folders = tuple(dict.fromkeys((main, *bare, spec.worktree)))
    return replace(spec, space_name=f"Fovea {project}", space_folders=folders)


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
    goal: str = "",
    permission_mode: str = "plan",
    launch_id: str = "",
    handoff_from: str = "",
    fovea_command: str = "fovea",
) -> LaunchOutcome:
    """Write the pending-launch declaration under `<state-root>` before spawning, so whichever of the
    session's own start hook / first `fovea prompt` or this function sees the native ID first links it."""
    tool = tool_for_launcher(launcher)
    if not tool and launcher not in ("", "none"):
        unknown = LaunchResult(
            tool="",
            launched=False,
            launcher_name=launcher,
            message=f"unknown launcher {launcher!r}; use {', '.join(choice for choice in LAUNCHER_CHOICES if choice)}",
        )
        return LaunchOutcome(unknown)
    if not tool:
        none = LaunchResult(
            tool="",
            launched=False,
            launcher_name=launcher or "none",
            message=f"no launcher; start an agent in {worktree} and give it {kickoff_path}",
        )
        return LaunchOutcome(none)
    launch_id = launch_id or secrets.token_hex(6)
    session_lc.prepare_launch(
        worktree, tool=tool, env=env, workstream_id=workstream_id, role=role, purpose=purpose, goal=goal, launch_id=launch_id,
        handoff_from=handoff_from,
    )
    log_dir = paths.worktree_state_dir(worktree, env.state_root)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = str(log_dir / f"fovea-launch-{launch_id}.log")
    native_id = opencode_launcher.assign_native_id() if tool == opencode_launcher.TOOL else ""
    hc_errors: list[str] = []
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
        display=display_target.target_for(
            launcher, herdr_running=lambda: _herdr_answers(hc_errors), window_open=herdr_core.window_open
        ),
        fovea_command=fovea_command,
    )
    if spec.display == DISPLAY_CORE:
        spec = _with_space(spec)
    attach_note = ""
    if launcher == display_target.CLAUDE_INTERACTIVE:
        result = claude_launcher.launch_interactive(spec, display_target.open)
    elif tool == "claude":
        result = claude_launcher.launch(spec)
    elif tool == codex_launcher.TOOL:
        result = codex_launcher.launch(spec, display_target.open)
    elif tool == agy_launcher.TOOL:
        result = agy_launcher.launch(spec, display_target.open)
    else:
        shown = opencode_launcher.launch(spec, display_target.open)
        attach_note = shown.message if shown.terminal else ""
        result = _confirmed(spec, shown)
    if not result.launched and result.native_id:
        # The session may have linked itself via the pending launch while confirmation was
        # waiting on a session list that stayed unreadable; that is a launched session.
        linked_rec = query.read_session(session_lc.session_id_of(tool, result.native_id), env.state_root)
        matches = linked_rec is not None and (
            (bool(workstream_id) and linked_rec.get("workstream_id") == workstream_id)
            or (not workstream_id and bool(purpose) and linked_rec.get("purpose") == purpose)
        )
        if linked_rec is not None and matches:
            note = "session linked itself before confirmation timed out"
            confirmed = replace(result, launched=True, message="\n".join(filter(None, (attach_note, note))))
            return LaunchOutcome(confirmed, linked_rec["id"], True)
    if not result.launched:
        if result.terminal:
            herdr_core.close(result.terminal, created_space=result.created_space)
        # The text of the failure is what tells a sandboxed caller to rerun outside its sandbox.
        if hc_errors and os.environ.get("CODEX_THREAD_ID", "").strip():
            result = replace(result, message=f"{result.message}\n`hc server status` failed: {hc_errors[0]}")
        session_lc.discard_pending_launch(worktree, tool=tool, env=env)
        return LaunchOutcome(result)
    if not result.native_id:
        return LaunchOutcome(result)
    facts = AgentSessionFacts(tool=tool, native_id=result.native_id, cwd=str(worktree))
    started = session_lc.start_from_pending(facts, env=env)
    return LaunchOutcome(result, started.record["id"], bool(started.record.get("workstream_id")))
