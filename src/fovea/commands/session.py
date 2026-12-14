"""`fovea session ...`, `fovea dismiss <id>` and `fovea finish`: inspect, re-purpose, lead-check, release, and
sweep sessions, and close a finished workstream."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git
from fovea.commands import runtime
from fovea.lifecycle import attention, lead
from fovea.lifecycle import finish as finish_lc
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import reviews as reviews_lc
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

    finish = subparsers.add_parser(
        "finish", help="Once the PR has landed: release this worktree's sessions and close its workstream"
    )
    runtime.add_session_args(finish)

    dismiss = subparsers.add_parser("dismiss", help="Destroy a session record now")
    dismiss.add_argument("id", help="Session ID (<tool>-<native_id>)")
    dismiss.add_argument("--force", action="store_true", help="Destroy even if the session may be running")


def _show(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    resolution = runtime.resolve_session(args, env)
    print(f"session_id: {resolution.record['id']}")
    print(json.dumps(resolution.record, indent=2))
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


def _caller_id(args: argparse.Namespace, env: LifecycleEnv) -> str:
    try:
        return str(runtime.resolve_session(args, env).record["id"])
    except session_lc.CallingSessionError:
        return ""


def _release(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    worktree = runtime.worktree_for_workstream(args.workstream)
    read = query.read_workstream(worktree) if worktree is not None else None
    tickets = workstream_lc.ticket_refs(read.record) if read is not None else None
    report = session_lc.release_for_close(
        args.workstream,
        outcome=args.outcome,
        running_check=runtime.running_check(_caller_id(args, env)),
        env=env,
        tickets=tickets,
    )
    _print_release(report)
    return 0


def handle_finish(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    worktree = runtime.worktree_of(args.dir)
    record = workstream_lc.ensure_v0(worktree, env=env) if worktree is not None else None
    if worktree is None or record is None:
        print("no workstream record here; nothing to close")
        return 0
    blocker = cleanup_blocker(worktree)
    if blocker:
        _refresh_pr(worktree, record, env)
        reviews_lc.finish_stage(worktree, env=env)
        finish_lc.hold(worktree, blocker, env=env)
        print(f"blocked: {blocker}; the workstream stays listed with [!] until a retry finds the worktree clean")
        return BLOCKED
    finish_lc.release(worktree, env=env)
    report = session_lc.release_for_close(
        record["id"],
        outcome="finished",
        running_check=runtime.running_check(_caller_id(args, env)),
        env=env,
        tickets=workstream_lc.ticket_refs(record),
    )
    _print_release(report)
    pr_state = _refresh_pr(worktree, record, env)
    reviews_lc.finish_stage(worktree, env=env)
    workstream_lc.close(worktree, outcome="finished", env=env, pr_state=pr_state)
    print(f"closed: {record['id']}")
    return 0


BLOCKED = 4
BLOCKER_PATHS_SHOWN = 3


def cleanup_blocker(worktree: Path) -> str:
    """What would stop the worktree's removal, in the words the alert shows; "" when nothing would."""
    changed = git.changed_paths(worktree)
    if changed is None:
        return "git cannot read the worktree's status"
    if not changed:
        return ""
    shown = ", ".join(changed[:BLOCKER_PATHS_SHOWN])
    more = f" (+{len(changed) - BLOCKER_PATHS_SHOWN} more)" if len(changed) > BLOCKER_PATHS_SHOWN else ""
    return f"uncommitted or untracked files: {shown}{more}"


def _refresh_pr(worktree: Path, record: dict[str, object], env: LifecycleEnv) -> str:
    branch = str(record.get("branch") or "")
    if not branch:
        return "stale"
    try:
        found = forge.find_pr(git.repo_slug(worktree), branch, cwd=str(worktree))
    except (git.GitError, forge.ForgeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"warning: PR lookup failed; closing with cached PR state ({exc})")
        return "stale"
    if found is None:
        return "stale" if record.get("prs") else "refreshed"
    pr_lc.record_pr(worktree, number=found.number, state=found.state, url=found.url, title=found.title,
                    merged_at=found.merged_at, env=env)
    return "refreshed"


def _print_release(report: session_lc.ReleaseReport) -> None:
    for sid in report.destroyed:
        print(f"destroyed: {sid}")
    for sid in report.unlinked + report.kept:
        rec = query.read_session(sid)
        tool = rec.get("tool", "") if rec else ""
        native = rec.get("native_id", "") if rec else ""
        hint = f" (remove with `opencode session delete {native}` or `fovea dismiss {sid}`)" if tool == "opencode" else ""
        print(f"unlinked: {sid}{hint}")


def _sweep(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    for sid in session_lc.sweep_unlinked(running_check=runtime.running_check(), env=env):
        print(f"destroyed: {sid}")
    return 0


def handle_dismiss(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(".")
    record = query.read_session(args.id)
    if record is None:
        return runtime.fail(f"no session record {args.id}")
    state = runtime.running_check()(record)
    if state in (session_lc.RUNNING, session_lc.UNKNOWN) and not args.force:
        label = "running" if state == session_lc.RUNNING else "possibly running (can't tell)"
        return runtime.fail(f"{args.id} is {label}; stop it first or pass --force", code=3)
    cleared = attention.clear_session(args.id, cleared_by="destroyed", resolution="cancelled", env=env)
    if record.get("workstream_id"):
        session_lc.unlink(args.id, reason="gone", env=env)
    session_lc.destroy(args.id, env=env)
    print(f"dismissed: {args.id}" + (f" ({len(cleared)} alert(s) cleared)" if cleared else ""))
    return 0


def handle(args: argparse.Namespace) -> int:
    commands = {
        "show": _show,
        "purpose": _purpose,
        "lead-check": _lead_check,
        "release": _release,
        "sweep": _sweep,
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
