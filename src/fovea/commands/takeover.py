"""`fovea takeover`: replace a workstream's lead with a new session (launched, or the caller with --here)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fovea.adapters.agent import opencode
from fovea.commands import launch, runtime
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import lead, takeover_caller
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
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
    runtime.add_session_args(
        p, "ID of the calling session, which becomes lead (<tool>-<native_id>); not the lead being replaced"
    )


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


def _is_lead(session_id: str, workstream_id: str, env: LifecycleEnv) -> bool:
    record = query.read_session(session_id, env.state_root)
    return (
        record is not None
        and record.get("workstream_id") == workstream_id
        and record.get("role") == "lead"
        and record.get("state") != "ended"
    )


def _print_role(caller: str, workstream_id: str, worktree: Path, args: argparse.Namespace, env: LifecycleEnv) -> int:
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


def _find_by_worktree(args: argparse.Namespace, worktree: Path, env: LifecycleEnv) -> str:
    probe = runtime.probe_for(runtime.calling_tool(args))
    if probe is None:
        raise runtime.no_probe()
    return takeover_caller.find_caller(worktree, probe, env)


def _record_found(tool: str, native: str, worktree: Path, env: LifecycleEnv) -> None:
    """It consumes no pending launch: that one awaits a launched session."""
    if query.read_session(session_lc.session_id_of(tool, native), env.state_root) is not None:
        return
    pid, started = runtime.process_of(tool, native, None) or (None, "")
    facts = AgentSessionFacts(tool=tool, native_id=native, cwd=str(worktree), pid=pid, process_started_at=started)
    session_lc.start(facts, env=env)


def _take_over_here(
    args: argparse.Namespace, worktree: Path, workstream_id: str, env: LifecycleEnv,
) -> int:
    tool = runtime.calling_tool(args)
    try:
        if args.session:
            session_lc.split_session_id(args.session)
        native = runtime.calling_native_id(args)
        found = not native
        if found:
            native = _find_by_worktree(args, worktree, env)
        caller = session_lc.session_id_of(tool, native)
        if _is_lead(caller, workstream_id, env):
            print(f"already lead of workstream {workstream_id}; nothing to take over")
            if found:
                print("found by worktree; if you are a different, new session, pass --session <tool>-<native_id> naming it")
            return _print_role(caller, workstream_id, worktree, args, env)
        if refusal := _running_lead(caller, workstream_id, args, env):
            return refusal
        if found:
            _record_found(tool, native, worktree, env)
        else:
            caller = runtime.resolve_session(args, env).record["id"]
    except (session_lc.CallingSessionError, ValueError) as exc:
        return runtime.fail(str(exc))

    _retire_leads(caller, workstream_id, env, keep=caller)
    lead.assign_role(caller, workstream_id, env=env, reason="takeover")
    record = query.read_session(caller, env.state_root)
    if record is not None and record.get("state") == "ended":
        session_lc.reconcile(caller, env=env, clear_attention=False, activity="")
    return _print_role(caller, workstream_id, worktree, args, env)


def _running_lead(caller: str, workstream_id: str, args: argparse.Namespace, env: LifecycleEnv) -> int:
    """The exit code refusing to replace a lead that may still be working; 0 when there is none."""
    check = runtime.running_check(caller)
    for current in lead.leads_of(workstream_id, env):
        if current["id"] == caller:
            continue
        state = check(current)
        if state in (session_lc.RUNNING, session_lc.UNKNOWN) and not args.yes:
            label = "running" if state == session_lc.RUNNING else "possibly running (can't tell)"
            return runtime.fail(f"lead {current['id']} is {label}; rerun with --yes to replace it", code=3)
    return 0


def _retire_leads(caller: str, workstream_id: str, env: LifecycleEnv, *, keep: str = "") -> list[dict[str, Any]]:
    replaced = [
        r for r in lead.begin_takeover(workstream_id, env=env, keep=keep) if r["id"] != caller
    ]
    for old in replaced:
        print(f"replaced: {old['id']} (ended, still lead until the new session links)")
    return replaced


def handle(args: argparse.Namespace) -> int:
    if conflict := runtime.session_tool_conflict(args):
        return runtime.fail(conflict)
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

    if args.here:
        return _take_over_here(args, worktree, workstream_id, env)

    caller = ""
    if args.session or runtime.calling_tool(args):
        try:
            caller = runtime.resolve_session(args, env).record["id"]
        except session_lc.CallingSessionError:
            pass
    if refusal := _running_lead(caller, workstream_id, args, env):
        return refusal
    replaced = _retire_leads(caller, workstream_id, env)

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
