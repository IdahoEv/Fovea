"""`fovea finish` (`/finalize`): prove the merge, close tickets and the workstream record, pull the base,
remove the worktree and branch, and shut down the calling session.

Exit 0 finished, 2 stopped before anything changed, 3 handed back (`handoff=<reason>`), 4 cleanup blocked."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from fovea.adapters.forge import github as forge
from fovea.adapters.tracker import TrackerError
from fovea.adapters.tracker import github as tracker
from fovea.adapters.worktree import git
from fovea.adapters.worktree import landing as probes
from fovea.commands import landing as collect_landing
from fovea.commands import runtime
from fovea.commands.session import caller_id, print_closing_notice, print_release
from fovea.lifecycle import finish as finish_lc
from fovea.lifecycle import landing as landing_lc
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import reviews as reviews_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query

Record = runtime.Record
EXIT_OK, EXIT_USAGE, EXIT_STOP, EXIT_HANDOFF, EXIT_BLOCKED = 0, 1, 2, 3, 4
BLOCKER_PATHS_SHOWN = 3
UNPUSHED_SHOWN = 3


class Handoff(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser(
        "finish",
        help="Once the PR has landed: close tickets and the workstream, pull the base, remove the worktree and branch",
    )
    p.add_argument("--branch", default="", help="Assert the checked-out branch is this one before finishing")
    p.add_argument("--ticket-closed", action="store_true", help="Re-run after closing a Shortcut ticket by hand")
    runtime.add_session_args(p)


def handle(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    worktree = runtime.worktree_of(args.dir)
    record = workstream_lc.ensure_v0(worktree, env=env) if worktree is not None else None
    if worktree is None or record is None:
        print("no workstream record here; nothing to close")
        return EXIT_OK
    branch = git.current_branch(worktree)
    if not branch:
        return runtime.fail("detached HEAD; check out the branch to finish", code=EXIT_USAGE)
    if args.branch and args.branch != branch:
        return runtime.fail(f"{worktree} is on '{branch}', not '{args.branch}'", code=EXIT_USAGE)
    recorded = str(record.get("branch") or "")
    if recorded and recorded != branch:
        return runtime.fail(f"the workstream records branch '{recorded}' but {worktree} is on '{branch}'", code=EXIT_USAGE)

    facts = collect_landing.collect(worktree, branch)
    verdict = landing_lc.verdict(facts)
    if verdict in landing_lc.STOP_VERDICTS:
        print(f"stopped={verdict}")
        print(f"reason={_reason(verdict, worktree)}")
        return EXIT_STOP
    if verdict != landing_lc.READY:
        return _hand_off(verdict, landing_lc.REASONS[verdict], [])

    base_worktree = next((w.path for w in git.list_worktrees(worktree, git_dirs=False) if w.branch == facts.base), "")
    if not base_worktree:
        return _hand_off("no-base-worktree", f"base branch {facts.base} has no worktree", [])

    blocker = cleanup_blocker(worktree)
    if blocker:
        _refresh_pr(worktree, record, env)
        reviews_lc.finish_stage(worktree, env=env)
        finish_lc.hold(worktree, blocker, env=env)
        print(f"blocked: {blocker}; the workstream stays listed with [!] until a retry finds the worktree clean")
        return EXIT_BLOCKED

    caller = _calling_record(args, worktree, record, env)
    locked = str(worktree) in probes.locked_paths(base_worktree)
    if locked and (caller is None or not _can_shut_down(caller)):
        return _hand_off("locked", f"{worktree} is locked by an agent-view session; stop it, then `git worktree unlock`", [])

    running = _sessions_not_stopped(args, worktree, record, caller, env)
    if running:
        return _hand_off("sessions-running", f"stop {', '.join(running)} before finishing; removing the worktree would strand them", [])

    done: list[str] = []
    kept: list[str] = []
    try:
        _close_tickets(worktree, record, facts, args.ticket_closed, done)
        pulled = probes.pull_ff_only(base_worktree, facts.base)
        if pulled:
            raise Handoff("needs-pull", f"`git -C {base_worktree} pull --ff-only` failed: {pulled}")
        done.append("pull")
        kept = _close_record(args, worktree, record, env)
        done.append("record")
        shutdown = _remove_checkout(worktree, base_worktree, facts, caller, locked, done)
    except Handoff as exc:
        code = _hand_off(exc.reason, exc.detail, done)
        # A retry finds no record, so this is the only chance to name what outlived it.
        _print_closing_notices(kept)
        return code

    landed = f"PR #{facts.pr.number}, merged as {facts.pr.merge_commit[:7]}" if facts.pr else facts.branch
    print(f"Finished {branch} ({landed}): {', '.join(done)}")
    print(f"closed: {record['id']}")
    print(shutdown)
    _print_closing_notices(kept + ([str(caller["id"])] if caller else []))
    return EXIT_OK


def _print_closing_notices(session_ids: list[str]) -> None:
    for sid in dict.fromkeys(session_ids):
        print_closing_notice(sid)


def _reason(verdict: str, worktree: Path) -> str:
    text = landing_lc.REASONS[verdict]
    if verdict == "local-commits":
        subjects = git.unpushed_commits(worktree) or []
        if subjects:
            text += f": {'; '.join(subjects[:UNPUSHED_SHOWN])}" + (" (+more)" if len(subjects) > UNPUSHED_SHOWN else "")
    return text


def _hand_off(reason: str, detail: str, done: list[str]) -> int:
    print(f"handoff={reason}")
    print(f"detail={detail.replace(chr(10), '; ')}")
    print(f"done={','.join(done)}")
    return EXIT_HANDOFF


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


def _close_tickets(
    worktree: Path, record: Record, facts: landing_lc.Facts, ticket_closed: bool, done: list[str]
) -> None:
    tickets = workstream_lc.ticket_refs(record)
    repo = git.repo_slug(worktree)
    body: str | None = None
    for ticket in tickets:
        if ticket["provider"] == "shortcut":
            if not ticket_closed:
                raise Handoff("shortcut", f"close sc-{ticket['id']} via the Shortcut MCP tools, then re-run with --ticket-closed")
            continue
        if ticket["provider"] != "github":
            continue
        try:
            if tracker.fetch(repo, ticket["id"], cwd=str(worktree)).state != "open":
                continue
            if facts.pr is not None:
                if body is None:
                    body = forge.pr_body(repo, facts.pr.number, cwd=str(worktree))
                if not landing_lc.claims_ticket(body, ticket["id"]):
                    raise Handoff("unclaimed-ticket", f"#{ticket['id']} is open and PR #{facts.pr.number} does not close it")
                comment = f"Landed in {facts.pr.merge_commit} (PR #{facts.pr.number})."
            else:
                comment = f"Landed on {facts.base}."
            tracker.close_issue(repo, ticket["id"], comment, cwd=str(worktree))
        except (TrackerError, forge.ForgeError, OSError, subprocess.SubprocessError, ValueError) as exc:
            raise Handoff("ticket-unreadable", str(exc)) from exc
        done.append(f"#{ticket['id']} closed")


def _calling_record(args: argparse.Namespace, worktree: Path, record: Record, env: LifecycleEnv) -> Record | None:
    """The calling session's record when it belongs to this workstream, or is unlinked and inside the worktree;
    read before release unlinks it."""
    caller = caller_id(args, env)
    found = query.read_session(caller, env.state_root) if caller else None
    if found is None:
        return None
    linked = found.get("workstream_id")
    return found if linked == record["id"] or (not linked and _inside(found, worktree)) else None


def _can_shut_down(caller: Record) -> bool:
    probe = runtime.probe_for(str(caller.get("tool", "")))
    return probe is not None and probe.can_schedule_shutdown


def _sessions_not_stopped(
    args: argparse.Namespace, worktree: Path, record: Record, caller: Record | None, env: LifecycleEnv
) -> list[str]:
    """Sessions other than the caller that removing the worktree would strand. A linked session in an unknown
    state is finished with its workstream; an unlinked one inside the worktree is not."""
    check = runtime.running_check(caller_id(args, env))
    own = str(caller["id"]) if caller else ""
    blocking = []
    for rec in query.list_sessions(env.state_root):
        linked = rec.get("workstream_id") == record["id"]
        if rec.get("id") == own or not (linked or _inside(rec, worktree)):
            continue
        state = check(rec)
        if state == session_lc.RUNNING or (state == session_lc.UNKNOWN and not linked and rec.get("state") != "ended"):
            blocking.append(str(rec["id"]))
    return blocking


def _inside(rec: Record, folder: Path) -> bool:
    cwd = rec.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        return Path(cwd).resolve().is_relative_to(folder.resolve())
    except OSError:
        return False


def _close_record(args: argparse.Namespace, worktree: Path, record: Record, env: LifecycleEnv) -> list[str]:
    """Release the workstream's sessions and close its record. Returns the session records that outlive it."""
    finish_lc.release(worktree, env=env)
    caller = caller_id(args, env)
    report = session_lc.release_for_close(
        str(record["id"]),
        outcome="finished",
        running_check=runtime.running_check(caller),
        env=env,
        tickets=workstream_lc.ticket_refs(record),
        caller_id=caller,
    )
    print_release(report)
    pr_state = _refresh_pr(worktree, record, env)
    reviews_lc.finish_stage(worktree, env=env)
    workstream_lc.close(worktree, outcome="finished", env=env, pr_state=pr_state)
    return report.unlinked + report.kept


def _remove_checkout(
    worktree: Path, base_worktree: str, facts: landing_lc.Facts, caller: Record | None, locked: bool, done: list[str]
) -> str:
    """Remove the worktree and branch from the base checkout, then schedule the caller's shutdown.
    Returns the line reporting the shutdown."""
    probe = runtime.probe_for(str(caller.get("tool", ""))) if caller else None
    delete_branch = ["sh", "-c", 'git -C "$1" update-ref -d "refs/heads/$2" "$3" && { git -C "$1" config --remove-section "branch.$2" || true; }',
                     "sh", base_worktree, facts.branch, facts.head]
    if locked:
        # The agent's own shutdown is what removes a locked agent-view checkout; it keeps the branch.
        if probe is None or caller is None:
            raise Handoff("locked", f"{worktree} is locked and the calling session's tool cannot be shut down")
        result = probe.schedule_shutdown(caller, then=delete_branch)
        if not result.stopped:
            raise Handoff("locked", f"{worktree} is locked and the session could not be shut down: {result.detail}")
        done.append("worktree and branch removal scheduled with session shutdown")
        return f"shutdown: {caller['id']} scheduled"
    try:
        git.remove_worktree(base_worktree, worktree)
    except git.GitError as exc:
        raise Handoff("remove-failed", str(exc)) from exc
    done.append("worktree removed")
    failure = probes.delete_branch_at(base_worktree, facts.branch, facts.head)
    if failure:
        raise Handoff("remove-failed", f"worktree removed; branch not deleted: {failure}")
    done.append("branch deleted")
    if probe is None or caller is None:
        return "shutdown: no calling session"
    result = probe.schedule_shutdown(caller)
    if result.stopped:
        return f"shutdown: {caller['id']} scheduled"
    return f"not shut down: {caller['id']} ({result.detail.replace('_', ' ')})"


def _refresh_pr(worktree: Path, record: Record, env: LifecycleEnv) -> str:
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
