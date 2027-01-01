"""`fovea session ...` and `fovea dismiss <id>`: inspect, re-purpose, lead-check, release, and sweep sessions."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from fovea.adapters.agent import codex as codex_agent
from fovea.commands import runtime
from fovea.contracts import StopResult
from fovea.lifecycle import attention, lead, sweep
from fovea.lifecycle import close as close_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record.schema import RecordError


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("session", help="Inspect or update the calling session's record")
    sub = p.add_subparsers(dest="session_cmd", required=True)

    show = sub.add_parser("show", help="Print the calling session's record")
    runtime.add_session_args(show)

    purpose = sub.add_parser("purpose", help="Set the session's purpose (talk/governor unlink it)")
    purpose.add_argument("purpose")
    purpose.add_argument("--source", default="user", choices=["user", "launcher", "agent"])
    runtime.add_session_args(purpose)

    check = sub.add_parser("lead-check", help="Take the lead if the current lead is not running")
    check.add_argument("--unattended", action="store_true", help="Never ask; stop instead")
    runtime.add_session_args(check)

    release = sub.add_parser("release", help="Before finish/drop: destroy stopped sessions, unlink running ones")
    release.add_argument("--workstream", required=True)
    release.add_argument("--outcome", choices=["finished", "dropped"], default="finished")
    runtime.add_session_args(release)

    sweep = sub.add_parser("sweep", help="Destroy unlinked records whose sessions ended or were removed")
    runtime.add_session_args(sweep)

    discover = sub.add_parser("discover", help="List Codex threads, running or not, and whether Fovea tracks them")
    discover.add_argument("--dir", default=".", help="Directory whose state root to read")

    dismiss = subparsers.add_parser("dismiss", help="Stop the session if needed, then destroy its record")
    dismiss.add_argument("id", help="Session ID (<tool>-<native_id>)")
    dismiss.add_argument("--session", default="", help="Calling session ID (<tool>-<native_id>)")
    dismiss.add_argument(
        "--force", action="store_true", help="Skip the manual-stop prompt (the automatic stop is still attempted)"
    )


def _show(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    resolution = runtime.resolve_session(args, env)
    print(f"session_id: {resolution.record['id']}")
    print(json.dumps(resolution.record, indent=2))
    return 0


def _discover(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    found = codex_agent.discover(codex_agent.config_dir())
    tracked = {str(r.get("id")) for r in query.list_sessions(env.state_root)}
    if not found:
        print("no codex threads found")
        return 0
    for thread, live in found:
        pid = f" pid={live.pid}" if live.pid else (" pid=shared" if live.shared else "")
        mark = "tracked" if session_lc.session_id_of(codex_agent.TOOL, thread.id) in tracked else "untracked"
        print(f"{thread.id}\t{live.state}{pid}\t{mark}\t{thread.cwd}")
    return 0


def _lead_check(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    resolution = runtime.resolve_session(args, env)
    worktree = runtime.worktree_of(args.dir)
    record = workstream_lc.ensure_v0(worktree, env=env) if worktree is not None else None
    if record is None or worktree is None:
        return runtime.fail("no workstream record in this worktree")
    workstream_id = record["id"]
    result = lead.check(
        workstream_id,
        caller_session_id=resolution.record["id"],
        running_check=runtime.running_check(resolution.record["id"]),
        env=env,
        unattended=args.unattended,
    )
    print(f"session_id: {resolution.record['id']}")
    print(f"lead-check: {result.outcome}" + (f" ({result.lead_id})" if result.lead_id else ""))
    if result.message:
        print(result.message)
    return 0 if result.outcome in ("is_lead", "took", "running") else 3


def caller_id(args: runtime.SessionArgs, env: LifecycleEnv) -> str:
    try:
        return str(runtime.resolve_session(args, env).record["id"])
    except session_lc.CallingSessionError:
        return ""


def _release(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    worktree = runtime.worktree_for_workstream(args.workstream)
    read = query.read_workstream(worktree) if worktree is not None else None
    tickets = workstream_lc.ticket_refs(read.record) if read is not None else None
    caller = caller_id(args, env)
    report = close_lc.release_for_close(
        args.workstream,
        outcome=args.outcome,
        running_check=runtime.running_check(caller),
        env=env,
        tickets=tickets,
        caller_id=caller,
    )
    print_release(report)
    return 0


def print_release(report: session_lc.ReleaseReport, *, out: TextIO | None = None) -> None:
    stream = out or sys.stdout
    for sid in report.destroyed:
        print(f"destroyed: {sid}", file=stream)
    for sid in report.unlinked + report.kept:
        print(f"unlinked: {sid}", file=stream)


def print_closing_notice(session_id: str, *, out: TextIO | None = None) -> None:
    """For a record that outlives its workstream: how to remove it if it lingers."""
    record = query.read_session(session_id)
    if record is None:
        return
    opencode = record.get("tool") == "opencode"
    cannot = " Fovea cannot close OpenCode sessions for you." if opencode else ""
    delete = f" (or `opencode session delete {record.get('native_id', '')}`)" if opencode else ""
    print(
        f"{session_id}: The workstream is finalized. This session is safe to close.{cannot} "
        f"If it still appears in `fovea list`, run `fovea dismiss {session_id}`{delete}.",
        file=out or sys.stdout,
    )


def _sweep(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    report = sweep.run(running_check=runtime.running_check(), env=env)
    for entry in report.cancelled:
        print(f"cancelled: {entry.get('wait_id', '')} (permission; session confirmed not running)")
    for sid in report.destroyed:
        print(f"destroyed: {sid}")
    return 0


HerdrStop = Callable[[dict[str, Any]], StopResult]


def _herdr_stop_seam(record: dict[str, Any]) -> StopResult:
    return StopResult(stopped=False)


def _confirm_manual_stop(record: dict[str, Any], state: str, detail: str = "") -> bool:
    sid = str(record.get("id", ""))
    tool = str(record.get("tool", ""))
    native = str(record.get("native_id", ""))
    if state == session_lc.RUNNING:
        why = f" ({detail.replace('_', ' ')})" if detail else ""
        lead_in = f"Could not stop {sid} automatically{why}."
    elif tool == "opencode" and native:
        lead_in = f"{sid} is possibly running (can't tell; `opencode session delete {native}` removes it)."
    else:
        lead_in = f"{sid} is possibly running (can't tell)."
    print(f"{lead_in} Stop it manually, then confirm to recheck [y/N]: ", end="", file=sys.stderr, flush=True)
    try:
        answer = sys.stdin.readline()
    except (EOFError, KeyboardInterrupt, OSError):
        print(file=sys.stderr)
        return False
    return answer.strip().lower() in ("y", "yes")


def ensure_stopped(
    record: dict[str, Any],
    *,
    caller_id: str = "",
    force: bool = False,
    herdr_stop: HerdrStop | None = None,
) -> int:
    sid = str(record.get("id", ""))

    def check_state() -> str:
        # Stopping must be judged on a fresh read, so no probe or background snapshot survives between checks.
        return runtime.running_check(caller_id)(record)

    state = check_state()
    if state in (session_lc.NOT_RUNNING, session_lc.REMOVED):
        return 0

    detail = ""
    if sid != caller_id:
        stop_herdr = _herdr_stop_seam if herdr_stop is None else herdr_stop
        herdr = stop_herdr(record)
        detail = herdr.detail
        if herdr.stopped:
            state = check_state()
            if state in (session_lc.NOT_RUNNING, session_lc.REMOVED):
                return 0
        probe = runtime.probe_for(str(record.get("tool", "")))
        if probe is not None:
            stopped = probe.stop_session(record)
            detail = stopped.detail
            state = check_state()
            if state in (session_lc.NOT_RUNNING, session_lc.REMOVED):
                return 0

    if force:
        return 0
    if sid == caller_id:
        return runtime.fail(
            f"{sid} is running (this is the calling session); pass --force to destroy its record", code=3
        )
    if not sys.stdin.isatty():
        label = "running" if state == session_lc.RUNNING else "possibly running (can't tell)"
        return runtime.fail(f"{sid} is {label}; stop it first or pass --force", code=3)
    if not _confirm_manual_stop(record, state, detail):
        return runtime.fail(f"{sid} was not dismissed", code=3)

    state = check_state()
    if state in (session_lc.NOT_RUNNING, session_lc.REMOVED):
        return 0
    if state == session_lc.RUNNING:
        return runtime.fail(f"{sid} is still running; stop it first or pass --force", code=3)
    print(f"warning: cannot verify that {sid} has stopped; dismissing", file=sys.stderr)
    return 0


def dismiss_session(record: dict[str, Any], *, caller_id: str = "", force: bool = False) -> int:
    rc = ensure_stopped(record, caller_id=caller_id, force=force)
    if rc != 0:
        return rc
    sid = str(record.get("id", ""))
    rec_cwd = record.get("cwd")
    cwd = rec_cwd if isinstance(rec_cwd, str) and rec_cwd and Path(rec_cwd).is_dir() else "."
    env = runtime.lifecycle_env(cwd)
    current = query.read_session(sid)
    if current is None:
        print(f"dismissed: {sid}")
        return 0
    cleared = attention.clear_session(sid, cleared_by="destroyed", resolution="cancelled", env=env)
    if current.get("workstream_id"):
        session_lc.unlink(sid, reason="gone", env=env)
    session_lc.destroy(sid, env=env)
    print(f"dismissed: {sid}" + (f" ({len(cleared)} alert(s) cleared)" if cleared else ""))
    return 0


def handle_dismiss(args: argparse.Namespace) -> int:
    record = query.read_session(args.id)
    if record is None:
        return runtime.fail(f"no session record {args.id}")
    return dismiss_session(
        record,
        caller_id=str(args.session or runtime.env_caller_session_id()),
        force=args.force,
    )


def handle(args: argparse.Namespace) -> int:
    commands = {
        "show": _show,
        "purpose": _purpose,
        "lead-check": _lead_check,
        "release": _release,
        "sweep": _sweep,
        "discover": _discover,
    }
    try:
        return commands[args.session_cmd](args)
    except session_lc.CallingSessionError as exc:
        return runtime.fail(str(exc))
    except RecordError as exc:
        return runtime.fail(str(exc))


def _purpose(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    resolution = runtime.resolve_session(args, env)
    record = session_lc.set_purpose(resolution.record["id"], args.purpose, source=args.source, env=env)
    print(f"session_id: {record['id']}")
    print(f"purpose: {record.get('purpose', '')}")
    print(session_lc.role_line(record))
    return 0
