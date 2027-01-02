"""`fovea handoff <agent>`: the lead launches another agent and passes it the workstream."""

from __future__ import annotations

import argparse
import os
import secrets
import shlex
import sys
import time
from pathlib import Path
from typing import Any

from fovea.commands import launch, readings, runtime, takeover
from fovea.lifecycle import handoff as handoff_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.lifecycle.review_runners import RUNNER_ENV_MARKER
from fovea.record import paths, query
from fovea.record.files import atomic_write_text
from fovea.record.schema import RecordError
from fovea.settings.resolve import explain_key

ACCEPT_WAIT_SECONDS = 180.0
SWAP_GRACE_SECONDS = 10.0
_POLL_SECONDS = 0.5
_USE_TAKEOVER = "start the replacement yourself with `fovea takeover`"

Record = dict[str, Any]


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("handoff", help="Pass this workstream's lead to a new agent session")
    p.add_argument("agent", choices=runtime.KNOWN_TOOLS, help="Agent that takes over")
    p.add_argument("--summary-file", required=True, help="Where the work stopped, written by this session")
    p.add_argument("--launcher", default="", choices=launch.LAUNCHER_CHOICES, help="Override the agent's launcher")
    runtime.add_session_args(p)


def _quota_exhausted(caller: Record, env: LifecycleEnv) -> bool:
    reading = readings.pulled(caller) or query.read_reading(str(caller["id"]), env.state_root) or {}
    now = time.time()
    for window in (reading.get("quota") or {}).values():
        used, resets_at = window.get("used_percentage"), window.get("resets_at")
        if isinstance(used, (int, float)) and used >= 100 and isinstance(resets_at, int) and resets_at > now:
            return True
    return False


def _refusal(caller: Record, workstream_id: str, env: LifecycleEnv) -> str:
    if os.environ.get(RUNNER_ENV_MARKER) or caller.get("parent_id"):
        return "an unattended process or subagent cannot hand off"
    if os.environ.get("CLAUDE_CODE_REMOTE"):
        return "a remote session cannot hand off"
    if caller.get("workstream_id") != workstream_id or caller.get("role") != "lead":
        return f"{caller['id']} is not this workstream's lead"
    if _quota_exhausted(caller, env):
        return "this session's quota is exhausted"
    return ""


def _launcher(agent: str, explicit: str, cwd: str, calling_tool: str) -> str:
    if explicit:
        return explicit
    ctx = runtime.settings_for(cwd, calling_tool=calling_tool)
    setting, _ = explain_key("launch.launcher", ctx)
    if setting is not None and setting.layer != "D":
        launcher = str(setting.value)
        if launch.tool_for_launcher(launcher) == agent or launcher == "none":
            return launcher
    return launch.claude_default("bg") if agent == "claude" else agent


def _write_kickoff(
    record: Record, worktree: Path, caller: Record, summary: str, env: LifecycleEnv, *, fovea_command: str,
) -> Path:
    state_dir = paths.worktree_state_dir(worktree, env.state_root)
    saved = state_dir / "fovea-handoff-summary.md"
    atomic_write_text(saved, summary, root=env.state_root)
    text = takeover.kickoff_text(record, worktree, [caller], fovea_command=fovea_command)
    text += f"\nUse `{fovea_command}` for Fovea commands in this session."
    text += f"\nThe previous lead handed off to you. After step 1, read its summary: {saved}\n"
    kickoff = state_dir / "fovea-kickoff-handoff.md"
    atomic_write_text(kickoff, text, root=env.state_root)
    return kickoff


def _lead_from(launch_id: str, env: LifecycleEnv) -> str:
    for rec in query.list_sessions(env.state_root):
        if rec.get("launch_id") == launch_id and rec.get("role") == "lead":
            return str(rec["id"])
    return ""


def _await_new_lead(caller_id: str, launch_id: str, env: LifecycleEnv) -> str:
    """The launched session's ID once it is lead, or "" after withdrawing the handoff."""
    deadline = time.monotonic() + ACCEPT_WAIT_SECONDS
    while True:
        if new_lead := _lead_from(launch_id, env):
            return new_lead
        now = time.monotonic()
        # A failed withdrawal can mean the claim landed and the role swap is still being written.
        if now >= deadline and (
            handoff_lc.cancel(caller_id, launch_id, env=env) or now >= deadline + SWAP_GRACE_SECONDS
        ):
            return ""
        time.sleep(_POLL_SECONDS)


def handle(args: argparse.Namespace) -> int:
    cwd = str(Path(args.dir).resolve())
    env = runtime.lifecycle_env(cwd)
    worktree = runtime.worktree_of(cwd)
    if worktree is None:
        return runtime.fail(f"{cwd} is not inside a git worktree")
    try:
        record = workstream_lc.ensure_v0(worktree, env=env)
        caller = runtime.resolve_session(args, env).record
    except (RecordError, session_lc.CallingSessionError) as exc:
        return runtime.fail(str(exc))
    if record is None:
        return runtime.fail(f"no workstream record in {worktree}")
    reason = _refusal(caller, record["id"], env)
    if reason:
        return runtime.fail(f"{reason}; {_USE_TAKEOVER}")
    launcher = _launcher(args.agent, args.launcher, cwd, str(caller.get("tool", "")))
    if launch.tool_for_launcher(launcher) != args.agent:
        return runtime.fail(f"launcher {launcher!r} does not launch {args.agent}")
    try:
        summary = Path(args.summary_file).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return runtime.fail(f"cannot read the handoff summary: {exc}")
    if not summary.strip():
        return runtime.fail("the handoff summary is empty")

    caller_id, launch_id = str(caller["id"]), secrets.token_hex(6)
    fovea_command = shlex.join([sys.executable, "-P", "-m", "fovea.cli"])
    kickoff = _write_kickoff(record, worktree, caller, summary, env, fovea_command=fovea_command)
    handoff_lc.open_handoff(caller_id, launch_id, env=env)
    new_lead = ""
    try:
        outcome = launch.launch_session(
            launcher=launcher,
            worktree=worktree,
            kickoff_path=kickoff,
            label=f"{record.get('slug', record['id'])} (handoff)",
            env=env,
            workstream_id=record["id"],
            role="helper",
            purpose="implement",
            launch_id=launch_id,
            handoff_from=caller_id,
            fovea_command=fovea_command,
        )
        if outcome.result.launched:
            new_lead = _await_new_lead(caller_id, launch_id, env)
    finally:
        if not new_lead:
            handoff_lc.cancel(caller_id, launch_id, env=env)
    if not new_lead:
        why = outcome.result.message
        if outcome.result.launched:
            waited = f"the new session did not accept within {ACCEPT_WAIT_SECONDS:.0f}s; close it if it opened"
            why = "\n".join(part for part in (waited, outcome.session_id, outcome.result.message) if part)
        old = query.read_session(caller_id, env.state_root) or {}
        if old.get("end_reason") == "replaced":
            return runtime.fail(f"{why}\nThis session is no longer lead; {_USE_TAKEOVER}")
        return runtime.fail(f"{why}\nYou are still lead. Retry: fovea handoff {args.agent} ...")
    print(f"handed off to {new_lead}; {caller_id} is ended (replaced)")
    if outcome.result.terminal:
        print(outcome.result.message)
    print("Stop working in this session. If resumed, it is a helper.")
    return 0
