"""`fovea merge` (`/merge`): sync-gate preflight, required-check enforcement, GitHub merge, branch delete."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git
from fovea.commands import runtime
from fovea.lifecycle import merge as merge_lc
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import sync_gate
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import explain_key, validate_context

EXIT_OK, EXIT_USAGE, EXIT_STOP = 0, 1, 2


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser(
        "merge",
        help="Merge this branch's PR after the sync gate and required checks",
    )
    p.add_argument(
        "--branch",
        default="",
        help="Assert the checked-out branch is this one before merging",
    )
    runtime.add_session_args(p)


def _usage_error(message: str) -> int:
    print(f"merge: {message}", file=sys.stderr)
    return EXIT_USAGE


def _stop(reason: str, detail: str = "") -> int:
    print(f"stopped={reason}")
    print(f"reason={detail or merge_lc.STOP_REASONS.get(reason, sync_gate.REASONS.get(reason, ''))}")
    return EXIT_STOP


def _stop_required(failures: tuple[merge_lc.RequiredFailure, ...]) -> int:
    for failure in failures:
        print(f"fovea merge: blocked by {failure.key}")
        print(f"  required by  {failure.location}")
        print(f"  state        {failure.state}")
        print(f"  to waive     tell your agent: \"skip the {failure.name} for this workstream\"")
    print("stopped=required-checks")
    details = "; ".join(
        f"{failure.key} {failure.status}: {failure.state} (required by {failure.location})"
        for failure in failures
    )
    print(f"reason={details}")
    return EXIT_STOP


def _configured_method(ctx: SettingsContext) -> str | None:
    winner, _ = explain_key("git.merge_method", ctx)
    return str(winner.value) if winner is not None else None


def _relation(worktree: Path, head: str, pr_head: str) -> str:
    if head == pr_head:
        return "equal"
    if not git.rev_verify(worktree, f"{pr_head}^{{commit}}"):
        return "behind"
    if git.is_ancestor(worktree, pr_head, head):
        return "ahead"
    if git.is_ancestor(worktree, head, pr_head):
        return "behind"
    return "diverged"


def _facts(worktree: Path, branch: str, repo: str) -> tuple[sync_gate.Facts, forge.MergePrStatus | None]:
    facts = sync_gate.Facts(head=git.head_sha(worktree))
    operation = git.operation_kind(worktree)
    if operation or git.unmerged_paths(worktree):
        facts.operation = operation or "merge"
        return facts, None
    paths = git.changed_paths(worktree)
    if paths is None:
        facts.status_ok = False
        return facts, None
    facts.dirty = paths
    status: forge.MergePrStatus | None = None
    if facts.dirty:
        return facts, None
    try:
        status = forge.merge_pr_status(repo, branch, cwd=str(worktree))
    except forge.ForgeError:
        facts.gh_ok = False
        return facts, None
    if status is None:
        facts.pr_found = False
        return facts, None
    facts.pr_found = True
    facts.pr_number = str(status.number)
    facts.pr_state = {"open": "OPEN", "merged": "MERGED", "closed": "CLOSED"}.get(
        status.state, status.state.upper()
    )
    facts.is_draft = status.draft
    facts.mergeable = {"clean": "MERGEABLE", "conflicting": "CONFLICTING"}.get(
        status.conflicts, "UNKNOWN"
    )
    facts.pr_head = status.head
    facts.base = status.base
    facts.head_vs_pr = _relation(worktree, facts.head, status.head)
    return facts, status


def _required_checks(
    worktree: Path,
    ctx: SettingsContext,
    status: forge.MergePrStatus | None,
) -> tuple[merge_lc.RequiredFailure, ...]:
    record: dict[str, object] | None = None
    record_error = ""
    try:
        read = query.read_workstream(worktree)
    except query.UnreadableRecord as exc:
        record_error = exc.reason
    else:
        if read is not None:
            record = read.record
    conditions = {
        "checks": status.checks if status is not None else "unknown",
        "approval": status.approval if status is not None else "unknown",
        "clean": status.conflicts if status is not None else "unknown",
    }
    return merge_lc.evaluate_required_checks(
        ctx,
        record,
        record_error=record_error,
        conditions=conditions,
    )


def _record_merged(worktree: Path, status: forge.MergePrStatus | None) -> None:
    try:
        read = query.read_workstream(worktree)
        if read is None:
            return
        env = runtime.lifecycle_env(worktree)
        number = status.number if status is not None else 0
        if not number:
            return
        pr_lc.record_pr(
            worktree,
            number=number,
            state="merged",
            url=status.url if status is not None else "",
            head=status.head if status is not None else "",
            head_source="remote",
            merged_at=env.now(),
            env=env,
        )
    except (OSError, ValueError, TypeError, RecordError, query.UnreadableRecord):
        pass


def _settings(
    worktree: Path, tool: str, *, base_ref: str = ""
) -> tuple[SettingsContext | None, int]:
    try:
        ctx = runtime.settings_for(worktree, calling_tool=tool, base_ref=base_ref)
    except git.GitError as exc:
        return None, _usage_error(str(exc))
    config_errors = [issue for issue in validate_context(ctx) if issue.severity == "error"]
    if config_errors:
        for issue in config_errors:
            print(
                f"merge: {issue.file}:{issue.line} [{issue.layer}] {issue.key}: {issue.message}",
                file=sys.stderr,
            )
        return None, EXIT_USAGE
    return ctx, EXIT_OK


def handle(args: argparse.Namespace) -> int:
    cwd = Path(args.dir).resolve()
    top = git.toplevel(cwd)
    if not top:
        return _usage_error("not inside a git worktree")
    worktree = Path(top)
    head_branch = git.current_branch(worktree)
    if not head_branch:
        return _usage_error("detached HEAD; check out the PR branch")
    if args.branch and args.branch != head_branch:
        return _usage_error(
            f"--branch {args.branch} differs from the checked-out branch {head_branch}; "
            "check it out first"
        )
    branch = head_branch
    repo = git.repo_slug(worktree)
    repo_arg = repo if "/" in repo else ""
    tool = runtime.calling_tool(args)
    facts, status = _facts(worktree, branch, repo_arg)
    base_ref = ""
    if status is not None and status.base:
        if git.rev_verify(worktree, f"refs/remotes/origin/{status.base}"):
            if not git.fetch_base(worktree, status.base):
                return _usage_error(f"git fetch origin {status.base} failed")
        try:
            base_ref = git.branch_ref(worktree, status.base)
        except git.GitError as exc:
            return _usage_error(str(exc))
    ctx, error_code = _settings(worktree, tool, base_ref=base_ref)
    if ctx is None:
        return error_code
    configured = _configured_method(ctx)
    verdict, reason = sync_gate.choose_verdict(facts)
    if verdict != "ready":
        if status is not None and verdict in ("conflict", "mergeable-unknown"):
            failures = _required_checks(worktree, ctx, status)
            if failures:
                return _stop_required(failures)
        print(sync_gate.render(facts, verdict, reason))
        return EXIT_STOP

    failures = _required_checks(worktree, ctx, status)
    if failures:
        return _stop_required(failures)

    method, why = merge_lc.resolve_method(configured, forge.allowed_merge_methods(repo_arg, cwd=str(worktree)))
    if not method:
        return _stop(why)

    assert status is not None
    error = forge.merge_pr(repo_arg, status.number, method, facts.pr_head, cwd=str(worktree))
    if error:
        return _stop("merge-failed", error)
    merge_state = forge.pr_merge_state(repo_arg, status.number, cwd=str(worktree))
    if merge_state != "MERGED":
        return _stop("not-merged" if merge_state else "merge-state-unknown")

    _record_merged(worktree, status)
    failure = forge.delete_remote_branch(repo, branch, facts.pr_head, cwd=str(worktree))
    tail = "remote branch deleted" if not failure else "remote branch kept"
    print(f"Merged #{facts.pr_number} ({method}) into {facts.base}; {tail}")
    if failure:
        print(f"warning=remote-branch-not-deleted: {failure}")
    return EXIT_OK
