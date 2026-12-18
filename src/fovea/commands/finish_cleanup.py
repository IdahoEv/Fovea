"""Remove a finished workstream's checkout and branch, and resume that removal after a failure."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.adapters.worktree import landing as probes
from fovea.commands import finish_shared as shared
from fovea.commands import runtime
from fovea.commands.session import caller_id, print_release
from fovea.lifecycle import cleanup as cleanup_lc
from fovea.lifecycle import close as close_lc
from fovea.lifecycle import finish as finish_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record.schema import RecordError
from fovea.telemetry.events import TelemetryError

Record = runtime.Record
Entry = query.WorkstreamEntry


def remove_checkout(
    workstream_id: str, cleanup: dict[str, Any], worktree: Path, caller: Record | None, locked: bool,
    done: list[str], env: LifecycleEnv, reporter: shared.Reporter,
) -> str:
    """Remove the worktree and branch from the base checkout, delete the record, then schedule the caller's
    shutdown. Returns the line reporting the shutdown."""
    base, branch, head = (str(cleanup[k]) for k in ("base_worktree", "branch", "head"))
    probe = runtime.probe_for(str(caller.get("tool", ""))) if caller else None
    if locked:
        # The agent's own shutdown is what removes a locked agent-view checkout; it keeps the branch.
        if probe is None or caller is None:
            raise shared.Handoff("locked", f"{worktree} is locked and the calling session's tool cannot be shut down")
        then = [sys.executable, "-m", "fovea.cli", "finish", "--cleanup", workstream_id, "--dir", base]
        result = probe.schedule_shutdown(caller, then=then, cwd=base)
        if not result.stopped:
            raise shared.Handoff("locked", f"{worktree} is locked and the session could not be shut down: {result.detail}")
        done.append("worktree and branch removal scheduled with session shutdown")
        return f"shutdown: {caller['id']} scheduled"
    _remove_folder(base, worktree)
    paths.clear_worktree_state(worktree, env.state_root)
    done.append("worktree removed")
    held = next((w.path for w in git.list_worktrees(base, git_dirs=False) if w.branch == branch), "")
    if held:
        raise shared.Handoff("remove-failed", f"worktree removed; branch not deleted: checked out at {held}")
    failure = probes.delete_branch_at(base, branch, head)
    if failure:
        raise shared.Handoff("remove-failed", f"worktree removed; branch not deleted: {failure}")
    done.append("branch deleted")
    if bool(cleanup.get("delete_remote")):
        remote = git.delete_remote_branch(base, branch, only_at=head)
        if remote:
            raise shared.Handoff("remove-failed", f"branch deleted locally; remote kept: {remote}")
        done.append("remote branch deleted")
        cleanup["delete_remote"] = False
        try:
            cleanup_lc.mark(workstream_id, cleanup, env=env)
        except (OSError, RecordError, TelemetryError):
            pass
    _complete(workstream_id, cleanup, env)
    if probe is None or caller is None:
        return "shutdown: no calling session"
    result = probe.schedule_shutdown(caller)
    if result.stopped:
        return f"shutdown: {caller['id']} scheduled"
    return f"not shut down: {caller['id']} ({result.detail.replace('_', ' ')})"


def _remove_folder(base: str, worktree: Path) -> None:
    if not shared.is_registered(base, worktree):
        if worktree.exists():
            raise shared.Handoff("remove-failed", f"git no longer knows {worktree}; check it and delete it by hand")
        return
    try:
        git.remove_worktree(base, worktree)
    except git.GitError as exc:
        raise shared.Handoff("remove-failed", str(exc)) from exc


def _complete(workstream_id: str, cleanup: dict[str, Any], env: LifecycleEnv) -> None:
    try:
        cleanup_lc.complete(workstream_id, cleanup, env=env, running_check=runtime.running_check())
    except close_lc.PendingSessionsError as exc:
        raise shared.Handoff("sessions-running", str(exc)) from exc
    except (OSError, TelemetryError) as exc:
        raise shared.Handoff("remove-failed", f"checkout removed; record not closed: {exc}") from exc


def _release_new_links(
    workstream_id: str, cleanup: dict[str, Any], caller: str, env: LifecycleEnv,
    reporter: shared.Reporter,
) -> list[str]:
    """Release sessions linked after the first finish failed, preserving the caller and open-alert records."""
    if not any(r.get("workstream_id") == workstream_id for r in query.list_sessions(env.state_root)):
        return []
    record = cleanup.get("record")
    report = close_lc.release_for_close(
        workstream_id,
        outcome="finished",
        running_check=runtime.running_check(caller),
        env=env,
        tickets=workstream_lc.ticket_refs(record) if isinstance(record, dict) else None,
        caller_id=caller,
    )
    print_release(report, out=reporter.out)
    released = report.unlinked + report.kept
    if released:
        kept = [str(s) for s in cleanup.get("kept", [])]
        cleanup["kept"] = kept + [s for s in released if s not in kept]
        cleanup_lc.mark(workstream_id, cleanup, env=env)
    return released


def find(args: shared.FinishRequest, worktree: Path | None, has_record: bool, env: LifecycleEnv) -> list[Entry]:
    """Pending cleanups for this folder; from a base checkout with no record of its own, the ones it owns."""
    here = (worktree or Path(args.dir)).resolve()
    entries = cleanup_lc.pending(env)
    found = [e for e in entries if e.path and Path(e.path).resolve() == here]
    if not found and not has_record:
        owned = [e for e in entries if Path(str((e.cleanup or {})["base_worktree"])).resolve() == here]
        # A `--branch` that matches none is reported by `resume`, not answered with "nothing to close".
        found = [e for e in owned if (e.cleanup or {})["branch"] == args.branch] or owned
    return found


def _delete_saved_remote(cleanup: dict[str, Any], reporter: shared.Reporter) -> shared.FinishResult | None:
    if not bool(cleanup.get("delete_remote")):
        return None
    remote = git.delete_remote_branch(
        str(cleanup.get("base_worktree", "")),
        str(cleanup.get("branch", "")),
        only_at=str(cleanup.get("head", "")),
    )
    if remote:
        return shared.hand_off("remove-failed", f"branch deleted locally; remote kept: {remote}", [], reporter)
    return None


def _fail(reporter: shared.Reporter, message: str, code: int) -> shared.FinishResult:
    print(f"error: {message}", file=reporter.err)
    return shared.FinishResult(code, reason=f"error: {message}")


def resume(args: shared.FinishRequest, found: list[Entry], env: LifecycleEnv) -> shared.FinishResult:
    reporter = args.reporter
    if len(found) > 1:
        branches = ", ".join(str((e.cleanup or {})["branch"]) for e in found)
        return _fail(
            reporter, f"several cleanups are pending; pass --branch with one of: {branches}",
            shared.EXIT_USAGE,
        )
    [entry] = found
    cleanup = entry.cleanup or {}
    branch, base = str(cleanup["branch"]), str(cleanup["base_worktree"])
    if args.branch and args.branch != branch:
        return _fail(reporter, f"the pending cleanup is for '{branch}', not '{args.branch}'", shared.EXIT_USAGE)
    disposition = close_lc.pending_resume(cleanup, Path(entry.path))
    if disposition.obligation != "remove-checkout-and-branch":
        if disposition.blocked:
            return shared.hand_off("cleanup-pending", disposition.blocked, [], reporter)
        remote_failure = _delete_saved_remote(cleanup, reporter)
        if remote_failure is not None:
            return remote_failure
        caller_session = caller_id(args, env)
        try:
            resume_result = close_lc.resume_pending(
                entry.id,
                cleanup,
                entry.path,
                running_check=runtime.running_check(caller_session),
                caller_id=caller_session,
                env=env,
            )
        except (RecordError, OSError, TelemetryError) as exc:
            return shared.hand_off("remove-failed", f"record not closed: {exc}", [], reporter)
        if resume_result.blocked:
            return shared.hand_off("sessions-running", resume_result.blocked, [], reporter)
        print(f"Finished {branch} (cleanup closed)", file=reporter.out)
        print(f"closed: {entry.id}", file=reporter.out)
        return shared.FinishResult(shared.EXIT_OK, removed=True)
    done: list[str] = []
    caller: Record | None = None
    new_notices: list[str] = []
    try:
        worktree = Path(entry.path)
        blocker = _check_checkout(entry.id, worktree, cleanup, env)
        if blocker:
            return shared.blocked(blocker, reporter)
        caller_session = caller_id(args, env)
        caller = shared.calling_record(caller_session, worktree, entry.id, env)
        locked = str(worktree) in probes.locked_paths(base)
        if locked and (caller is None or not shared.can_shut_down(caller)):
            raise shared.Handoff("locked", shared.locked_detail(worktree))
        kept = [str(s) for s in cleanup.get("kept", [])]
        running = shared.sessions_not_stopped(caller_session, worktree, entry.id, caller, env, released=kept)
        if running:
            raise shared.Handoff("sessions-running", shared.stranded_detail(running))
        new_notices = _release_new_links(entry.id, cleanup, caller_session, env, reporter)
        shutdown = remove_checkout(entry.id, cleanup, worktree, caller, locked, done, env, reporter)
    except shared.Handoff as exc:
        result = shared.hand_off(exc.reason, exc.detail, done, reporter)
        shared.print_closing_notices(new_notices, reporter)
        return result
    print(f"Finished {branch} (cleanup resumed): {', '.join(done)}", file=reporter.out)
    print(f"{'pending' if locked else 'closed'}: {entry.id}", file=reporter.out)
    print(shutdown, file=reporter.out)
    shared.print_closing_notices(kept + ([str(caller["id"])] if caller else []) + new_notices, reporter)
    return shared.FinishResult(shared.EXIT_OK, removed=not worktree.exists())


def run_scheduled(args: shared.FinishRequest, env: LifecycleEnv) -> shared.FinishResult:
    """The command a session's shutdown runs once its locked checkout is gone: no caller to check or stop."""
    reporter = args.reporter
    entry = next((e for e in cleanup_lc.pending(env) if e.id == args.cleanup), None)
    if entry is None:
        print("no pending cleanup; nothing to close", file=reporter.out)
        return shared.FinishResult(shared.EXIT_OK)
    cleanup = entry.cleanup or {}
    worktree = Path(entry.path)
    disposition = close_lc.pending_resume(cleanup, worktree)
    if disposition.obligation != "remove-checkout-and-branch":
        if disposition.blocked:
            return shared.hand_off("cleanup-pending", disposition.blocked, [], reporter)
        remote_failure = _delete_saved_remote(cleanup, reporter)
        if remote_failure is not None:
            return remote_failure
        caller_session = caller_id(args, env)
        try:
            resume_result = close_lc.resume_pending(
                entry.id,
                cleanup,
                entry.path,
                running_check=runtime.running_check(caller_session),
                caller_id=caller_session,
                env=env,
            )
        except (RecordError, OSError, TelemetryError) as exc:
            return shared.hand_off("remove-failed", f"record not closed: {exc}", [], reporter)
        if resume_result.blocked:
            return shared.hand_off("sessions-running", resume_result.blocked, [], reporter)
        print(f"closed: {entry.id}", file=reporter.out)
        return shared.FinishResult(shared.EXIT_OK, removed=True)
    done: list[str] = []
    new_notices: list[str] = []
    try:
        blocker = _check_checkout(entry.id, worktree, cleanup, env)
        if blocker:
            return shared.blocked(blocker, reporter)
        kept = [str(s) for s in cleanup.get("kept", [])]
        running = shared.sessions_not_stopped("", worktree, entry.id, None, env, released=kept)
        if running:
            raise shared.Handoff("sessions-running", shared.stranded_detail(running))
        new_notices = _release_new_links(entry.id, cleanup, "", env, reporter)
        remove_checkout(entry.id, cleanup, worktree, None, False, done, env, reporter)
    except shared.Handoff as exc:
        result = shared.hand_off(exc.reason, exc.detail, done, reporter)
        shared.print_closing_notices(new_notices, reporter)
        return result
    shared.print_closing_notices(new_notices, reporter)
    print(f"closed: {entry.id}", file=reporter.out)
    return shared.FinishResult(shared.EXIT_OK, removed=not worktree.exists())


def _check_checkout(workstream_id: str, worktree: Path, cleanup: dict[str, Any], env: LifecycleEnv) -> str:
    """Recheck a checkout that is still there before removing it; returns what blocks removal."""
    if not worktree.is_dir() or not shared.is_registered(str(cleanup["base_worktree"]), worktree):
        return ""
    branch = str(cleanup["branch"])
    has_record = paths.workstream_path(worktree).is_file()
    if git.current_branch(worktree) != branch or git.head_sha(worktree, f"refs/heads/{branch}") != cleanup["head"]:
        detail = f"{worktree} has changed since it was finished; check its commits"
        if has_record and _is_own_record(worktree, workstream_id, branch):
            cleanup_lc.reopen(workstream_id, env=env)
            detail += ", then `fovea finish` from the worktree proves the merge again"
        raise shared.Handoff("branch-moved", detail)
    blocker = shared.cleanup_blocker(worktree)
    if has_record:
        if blocker:
            finish_lc.hold(worktree, blocker, env=env)
        else:
            finish_lc.release(worktree, env=env)
    return blocker


def _is_own_record(worktree: Path, workstream_id: str, branch: str) -> bool:
    """Whether the folder still holds this workstream; a reused folder's record must not reactivate it."""
    try:
        read = query.read_workstream(worktree)
    except query.UnreadableRecord:
        return False
    return read is not None and (read.record.get("id") == workstream_id or read.record.get("branch") == branch)
