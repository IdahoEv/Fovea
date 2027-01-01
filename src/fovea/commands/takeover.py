"""`fovea takeover`: replace a workstream's lead with a new session (launched, or the caller with --here)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fovea.adapters.agent import opencode
from fovea.commands import launch, runtime
from fovea.lifecycle import lead
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths
from fovea.record.files import atomic_write_text
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("takeover", help="Replace this worktree's lead session")
    p.add_argument("--here", action="store_true", help="Make the calling session the lead instead of launching")
    p.add_argument("--kickoff", action="store_true", help="With --here: print the worktree kickoff file after linking")
    p.add_argument(
        "--launcher", default="", choices=launch.LAUNCHER_CHOICES,
        help="bg, opencode[-terminal|-headless], codex[-herdr|-terminal], agy[-herdr|-terminal], or none",
    )
    p.add_argument("--yes", action="store_true", help="Replace a lead that is running or can't be checked")
    runtime.add_session_args(p)


def _workstream(worktree: Path, env: LifecycleEnv) -> dict[str, Any]:
    record = workstream_lc.ensure_v0(worktree, env=env)
    if record is None:
        raise RecordError(f"no workstream record in {worktree}")
    return record


def kickoff_text(
    record: dict[str, Any], worktree: Path, replaced: list[dict[str, Any]], *, fovea_command: str = "fovea",
) -> str:
    tickets = ", ".join(f"{t.get('provider')}#{t.get('id')}" for t in record.get("tickets", [])) or "none"
    lines = [
        f"You are taking over as lead of workstream {record['id']} ({record.get('slug', '')}).",
        "",
        f"1. Run `{fovea_command} prompt kickoff` and follow what it prints.",
        "2. Read the previous lead's transcript (below) and the branch history before changing anything.",
        f"3. Run `{fovea_command} next` to get the current step of the ticket cycle, and continue from there.",
        "",
        f"Worktree: {worktree}",
        f"Branch: {record.get('branch', '')}",
        f"Tickets: {tickets}",
        f"Stage: {record.get('stage', '')}",
    ]
    for old in replaced:
        transcript = old.get("transcript_path") or "(no transcript path recorded)"
        lines.append(f"Previous lead: {old['id']} — transcript: {transcript}")
    return "\n".join(lines) + "\n"


def handle(args: argparse.Namespace) -> int:
    cwd = str(Path(args.dir).resolve())
    env = runtime.lifecycle_env(cwd)
    worktree = runtime.worktree_of(cwd)
    if worktree is None:
        return runtime.fail(f"{cwd} is not inside a git worktree")
    try:
        record = _workstream(worktree, env)
    except RecordError as exc:
        return runtime.fail(str(exc))
    workstream_id = record["id"]

    caller = ""
    if args.here or args.session or runtime.calling_tool(args):
        try:
            caller = runtime.resolve_session(args, env).record["id"]
        except session_lc.CallingSessionError as exc:
            if args.here:
                return runtime.fail(str(exc))
    check = runtime.running_check(caller)
    for current in lead.leads_of(workstream_id, env):
        if current["id"] == caller:
            continue
        state = check(current)
        if state in (session_lc.RUNNING, session_lc.UNKNOWN) and not args.yes:
            label = "running" if state == session_lc.RUNNING else "possibly running (can't tell)"
            return runtime.fail(f"lead {current['id']} is {label}; rerun with --yes to replace it", code=3)

    replaced = lead.begin_takeover(workstream_id, env=env, keep=caller if args.here else "")
    replaced = [r for r in replaced if r["id"] != caller]
    for old in replaced:
        print(f"replaced: {old['id']} (ended, still lead until the new session links)")

    if args.here:
        lead.assign_role(caller, workstream_id, env=env, reason="takeover")
        print(f"session_id: {caller}")
        print(f"role: lead (workstream {workstream_id})")
        if args.kickoff:
            kickoff = paths.worktree_state_dir(worktree, env.state_root) / "fovea-kickoff.md"
            if kickoff.is_file():
                print("")
                print(kickoff.read_text(encoding="utf-8").rstrip())
            else:
                print(f"kickoff: none found at {kickoff}")
        return 0

    calling_tool = runtime.calling_tool(args)
    launcher = args.launcher or str(resolve("launch.launcher", runtime.settings_for(cwd, calling_tool=calling_tool)))
    kickoff = paths.worktree_state_dir(worktree, env.state_root) / "fovea-kickoff-takeover.md"
    atomic_write_text(kickoff, kickoff_text(record, worktree, replaced), root=env.state_root)
    outcome = launch.launch_session(
        launcher=launcher,
        worktree=worktree,
        kickoff_path=kickoff,
        label=f"{record.get('slug', workstream_id)} (takeover)",
        env=env,
        workstream_id=workstream_id,
        role="lead",
        purpose="implement",
    )
    if not outcome.result.launched:
        print(outcome.result.message)
        if outcome.result.tool == opencode.TOOL and outcome.result.native_id:
            print(launch.resume_line(worktree, outcome.result.native_id))
        print(f"kickoff: {kickoff}")
        return 0 if launcher == "none" else 1
    print(f"launched: {outcome.result.launcher_name}" + (f" {outcome.session_id}" if outcome.session_id else ""))
    if outcome.result.message:
        print(outcome.result.message)
    return 0
