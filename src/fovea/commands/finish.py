"""`fovea finish` (`/finalize`): prove the merge, close tickets and the workstream record, pull the base,
remove the worktree and branch, and shut down the calling session.

A workstream stays `cleanup-pending` until the removal succeeds; a rerun resumes there.

Exit 0 finished, 2 stopped before anything changed, 3 handed back (`handoff=<reason>`), 4 cleanup blocked."""

from __future__ import annotations

import argparse
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fovea.adapters.forge import github as forge
from fovea.adapters.tracker import TrackerError
from fovea.adapters.tracker import github as tracker
from fovea.adapters.worktree import git
from fovea.adapters.worktree import landing as probes
from fovea.commands import finish_cleanup, runtime
from fovea.commands import finish_shared as shared
from fovea.commands import landing as collect_landing
from fovea.commands.session import caller_id, print_release
from fovea.lifecycle import cleanup as cleanup_lc
from fovea.lifecycle import close as close_lc
from fovea.lifecycle import finish as finish_lc
from fovea.lifecycle import landing as landing_lc
from fovea.lifecycle import pipeline as pipeline_lc
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import reviews as reviews_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths

Record = runtime.Record
EXIT_OK, EXIT_USAGE, EXIT_STOP = shared.EXIT_OK, shared.EXIT_USAGE, shared.EXIT_STOP
UNPUSHED_SHOWN = 3


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser(
        "finish",
        help="Once the PR has landed: close tickets and the workstream, pull the base, remove the worktree and branch",
    )
    p.add_argument("--branch", default="", help="Assert the checked-out branch is this one before finishing")
    p.add_argument("--ticket-closed", action="store_true", help="Re-run after closing a Shortcut ticket by hand")
    p.add_argument("--cleanup", default="", help=argparse.SUPPRESS)
    runtime.add_session_args(p)


def handle(args: argparse.Namespace) -> int:
    reporter = shared.default_reporter()
    return finish_worktree(
        Path(args.dir),
        branch=args.branch,
        ticket_closed=args.ticket_closed,
        env=runtime.lifecycle_env(args.dir),
        cleanup=args.cleanup,
        session=args.session,
        tool=args.tool,
        reporter=reporter,
    ).code


def finish_worktree(
    worktree: Path,
    *,
    branch: str = "",
    ticket_closed: bool = False,
    env: LifecycleEnv | None = None,
    cleanup: str = "",
    session: str = "",
    tool: str = "none",
    reporter: shared.Reporter | None = None,
    delete_remote: bool = False,
    prune_session_ids: tuple[str, ...] = (),
    prune_session_links: Mapping[str, str] | None = None,
    pipeline_timeout: float = pipeline_lc.DEFAULT_TIMEOUT_SECONDS,
) -> shared.FinishResult:
    """Finish one worktree with a typed result, for CLI and batch cleanup callers."""
    env = env or runtime.lifecycle_env(worktree)
    request = shared.FinishRequest(
        dir=str(worktree), branch=branch, ticket_closed=ticket_closed, cleanup=cleanup,
        session=session, tool=tool,
        reporter=reporter or shared.default_reporter(),
        delete_remote=delete_remote,
        prune_session_ids=prune_session_ids,
        prune_session_links=prune_session_links,
        pipeline_timeout=pipeline_timeout,
    )
    return finish_cleanup.run_scheduled(request, env) if cleanup else _finish(request, env)


def _fail(reporter: shared.Reporter, message: str, code: int) -> shared.FinishResult:
    print(f"error: {message}", file=reporter.err)
    return shared.FinishResult(code, reason=f"error: {message}")


def _finish(request: shared.FinishRequest, env: LifecycleEnv) -> shared.FinishResult:
    reporter = request.reporter
    worktree = runtime.worktree_of(request.dir)
    record = workstream_lc.ensure_v0(worktree, env=env) if worktree is not None else None
    pending = finish_cleanup.find(request, worktree, record is not None, env)
    if pending:
        return finish_cleanup.resume(request, pending, env)
    if worktree is None or record is None:
        if worktree is not None and _is_leftover(worktree):
            detail = f"no workstream record, but {worktree} is still checked out; `fovea worktree prune --yes` removes it once landed"
            return shared.hand_off("no-record", detail, [], reporter)
        print("no workstream record here; nothing to close", file=reporter.out)
        return shared.FinishResult(EXIT_OK, removed=False)
    branch = git.current_branch(worktree)
    if not branch:
        return _fail(reporter, "detached HEAD; check out the branch to finish", code=EXIT_USAGE)
    if request.branch and request.branch != branch:
        return _fail(reporter, f"{worktree} is on '{branch}', not '{request.branch}'", code=EXIT_USAGE)
    recorded = str(record.get("branch") or "")
    if recorded and recorded != branch:
        return _fail(
            reporter,
            f"the workstream records branch '{recorded}' but {worktree} is on '{branch}'",
            code=EXIT_USAGE,
        )

    facts = collect_landing.collect(worktree, branch)
    verdict = landing_lc.verdict(facts)
    if verdict in landing_lc.STOP_VERDICTS:
        text = _reason(verdict, worktree)
        print(f"stopped={verdict}", file=reporter.out)
        print(f"reason={text}", file=reporter.out)
        return shared.FinishResult(EXIT_STOP, reason=f"stopped={verdict} reason={text}")
    if verdict != landing_lc.READY:
        return shared.hand_off(verdict, landing_lc.REASONS[verdict], [], reporter)

    base_worktree = next((w.path for w in git.list_worktrees(worktree, git_dirs=False) if w.branch == facts.base), "")
    if not base_worktree:
        return shared.hand_off("no-base-worktree", f"base branch {facts.base} has no worktree", [], reporter)

    pipeline_stop = _wait_for_pipeline(worktree, facts, reporter, timeout=request.pipeline_timeout)
    if pipeline_stop is not None:
        return pipeline_stop

    blocker = shared.cleanup_blocker(worktree)
    if blocker:
        _refresh_pr(worktree, record, env, reporter)
        reviews_lc.finish_stage(worktree, env=env)
        finish_lc.hold(worktree, blocker, env=env)
        return shared.blocked(blocker, reporter)

    session = caller_id(request, env)
    caller = shared.calling_record(session, worktree, record["id"], env)
    locked = str(worktree) in probes.locked_paths(base_worktree)
    if locked and (caller is None or not shared.can_shut_down(caller)):
        return shared.hand_off("locked", shared.locked_detail(worktree), [], reporter)

    running = shared.sessions_not_stopped(session, worktree, record["id"], caller, env)
    if running:
        return shared.hand_off("sessions-running", shared.stranded_detail(running), [], reporter)

    done: list[str] = []
    kept: list[str] = []
    try:
        _close_tickets(worktree, record, facts, request.ticket_closed, done)
        pulled = probes.pull_ff_only(base_worktree, facts.base)
        if pulled:
            raise shared.Handoff("needs-pull", f"`git -C {base_worktree} pull --ff-only` failed: {pulled}")
        done.append("pull")
        cleanup = _close_record(
            request, worktree, record, base_worktree, facts, env, delete_remote=request.delete_remote,
            session_ids=request.prune_session_ids, session_links=request.prune_session_links,
        )
        kept = cleanup["kept"]
        done.append("record")
        shutdown = finish_cleanup.remove_checkout(
            record["id"], cleanup, worktree, caller, locked, done, env, reporter
        )
    except shared.Handoff as exc:
        result = shared.hand_off(exc.reason, exc.detail, done, reporter)
        # A later run may come from elsewhere, so name now what outlives the workstream.
        shared.print_closing_notices(kept, reporter)
        return result

    landed = f"PR #{facts.pr.number}, merged as {facts.pr.merge_commit[:7]}" if facts.pr else facts.branch
    print(f"Finished {branch} ({landed}): {', '.join(done)}", file=reporter.out)
    print(f"{'pending' if locked else 'closed'}: {record['id']}", file=reporter.out)
    print(shutdown, file=reporter.out)
    shared.print_closing_notices(kept + ([str(caller["id"])] if caller else []), reporter)
    return shared.FinishResult(EXIT_OK, removed=not worktree.exists())


def _is_retryable_check_error(exc: BaseException) -> bool:
    if isinstance(exc, (forge.RateLimited, subprocess.TimeoutExpired)):
        return True
    return isinstance(exc, forge.ForgeError) and isinstance(exc.__cause__, subprocess.TimeoutExpired)


def _wait_for_pipeline(
    worktree: Path,
    facts: landing_lc.Facts,
    reporter: shared.Reporter,
    *,
    timeout: float = pipeline_lc.DEFAULT_TIMEOUT_SECONDS,
) -> shared.FinishResult | None:
    """Wait for the merge commit's base-branch checks to pass; return a stop or handoff result otherwise."""
    if facts.pr is None or not facts.pr.merge_commit:
        return None
    repo = git.repo_slug(worktree)
    sha = facts.pr.merge_commit
    interval = pipeline_lc.DEFAULT_INTERVAL_SECONDS
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            checks = forge.commit_checks(repo, sha, cwd=str(worktree))
        except (forge.ForgeError, git.GitError, OSError, subprocess.SubprocessError, ValueError) as exc:
            remaining = deadline - time.monotonic()
            if _is_retryable_check_error(exc) and remaining > 0:
                time.sleep(min(interval, remaining))
                continue
            return shared.hand_off("checks-unreadable", str(exc), [], reporter)
        verdict = pipeline_lc.evaluate(checks)
        if verdict.status == pipeline_lc.PASSING:
            return None
        if verdict.status == pipeline_lc.FAILED:
            detail = pipeline_lc.format_detail(verdict)
            print(f"stopped={pipeline_lc.FAILED}", file=reporter.out)
            print(f"reason={detail}", file=reporter.out)
            return shared.FinishResult(EXIT_STOP, reason=f"stopped={pipeline_lc.FAILED} reason={detail}")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            detail = pipeline_lc.format_detail(verdict)
            print(f"stopped={pipeline_lc.PENDING}", file=reporter.out)
            print(f"reason={detail}", file=reporter.out)
            return shared.FinishResult(EXIT_STOP, reason=f"stopped={pipeline_lc.PENDING} reason={detail}")
        time.sleep(min(interval, remaining))


def _is_leftover(worktree: Path) -> bool:
    """A linked checkout of a topic branch, which a finished workstream should not leave behind."""
    gitdir = paths.git_dir(worktree)
    if gitdir is None or gitdir == paths.common_dir(gitdir):
        return False
    return git.current_branch(worktree) != git.default_branch(worktree)


def _reason(verdict: str, worktree: Path) -> str:
    text = landing_lc.REASONS[verdict]
    if verdict == "local-commits":
        subjects = git.unpushed_commits(worktree) or []
        if subjects:
            text += f": {'; '.join(subjects[:UNPUSHED_SHOWN])}" + (" (+more)" if len(subjects) > UNPUSHED_SHOWN else "")
    return text


def _close_tickets(
    worktree: Path, record: Record, facts: landing_lc.Facts, ticket_closed: bool, done: list[str]
) -> None:
    tickets = workstream_lc.ticket_refs(record)
    repo = git.repo_slug(worktree)
    body: str | None = None
    for ticket in tickets:
        if ticket["provider"] == "shortcut":
            if not ticket_closed:
                raise shared.Handoff("shortcut", f"close sc{ticket['id']} via the Shortcut MCP tools, then re-run with --ticket-closed")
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
                    raise shared.Handoff("unclaimed-ticket", f"#{ticket['id']} is open and PR #{facts.pr.number} does not close it")
                comment = f"Landed in {facts.pr.merge_commit} (PR #{facts.pr.number})."
            else:
                comment = f"Landed on {facts.base}."
            tracker.close_issue(repo, ticket["id"], comment, cwd=str(worktree))
        except (TrackerError, forge.ForgeError, OSError, subprocess.SubprocessError, ValueError) as exc:
            raise shared.Handoff("ticket-unreadable", str(exc)) from exc
        done.append(f"#{ticket['id']} closed")


def _close_record(
    request: shared.FinishRequest, worktree: Path, record: Record, base_worktree: str, facts: landing_lc.Facts,
    env: LifecycleEnv, *, delete_remote: bool = False,
    session_ids: tuple[str, ...] = (), session_links: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Release the workstream's sessions, finish its record and mark it `cleanup-pending`. Returns what the
    removal needs, including the session records that outlive the workstream."""
    finish_lc.release(worktree, env=env)
    caller = caller_id(request, env)
    report = close_lc.release_for_close(
        str(record["id"]),
        outcome="finished",
        running_check=runtime.running_check(caller),
        env=env,
        tickets=workstream_lc.ticket_refs(record),
        caller_id=caller,
    )
    print_release(report, out=request.reporter.out)
    pr_state = _refresh_pr(worktree, record, env, request.reporter)
    reviews_lc.finish_stage(worktree, env=env)
    pending = close_lc.PendingCleanup(
        handler="finish",
        record=workstream_lc.ensure_v0(worktree, env=env) or {},
        repo=workstream_lc.repo_of(worktree),
        base_worktree=base_worktree,
        branch=facts.branch,
        head=facts.head,
        pr_state=pr_state,
        kept=tuple(report.unlinked + report.kept),
        session_ids=tuple(session_ids),
        session_links=dict(session_links or {}),
        delete_remote=delete_remote,
    )
    cleanup = pending.to_dict()
    cleanup_lc.mark(str(record["id"]), cleanup, env=env)
    return cleanup


def _refresh_pr(
    worktree: Path, record: Record, env: LifecycleEnv, reporter: shared.Reporter | None = None
) -> str:
    branch = str(record.get("branch") or "")
    if not branch:
        return "stale"
    try:
        found = forge.find_pr(git.repo_slug(worktree), branch, cwd=str(worktree))
    except (git.GitError, forge.ForgeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print(
            f"warning: PR lookup failed; closing with cached PR state ({exc})",
            file=(reporter or shared.default_reporter()).out,
        )
        return "stale"
    if found is None:
        return "stale" if record.get("prs") else "refreshed"
    pr_lc.record_pr(worktree, number=found.number, state=found.state, url=found.url, title=found.title,
                    merged_at=found.merged_at, env=env)
    return "refreshed"
