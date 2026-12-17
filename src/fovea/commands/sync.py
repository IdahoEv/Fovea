"""`fovea sync` (`/sync`): fetch `origin/<base>`, merge or rebase it in, push.

Exit 0   up to date (one line, nothing changed), or synced and pushed (one line).
Exit 3   hand back: `handoff=<conflict|unresolved|push-failed>`, `detail=`, `files=`,
         `base=`, `method=`, `next=` — the command that resolves that handoff
         (`fovea sync --finish`, or plain `fovea sync` when the remote branch diverged).
Exit 1   precondition error: not a repo, detached HEAD, on the base branch, dirty
         tree or a merge/rebase already in progress, invalid `git.sync_method`.

`--finish` completes the merge/rebase the caller resolved, then pushes; it also
retries a recorded push that failed after a clean sync. Nothing is force-pushed
except a rebase push with `--force-with-lease` pinned to the remote OID fetched
before the rebase.
"""

from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git
from fovea.commands import runtime
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle.context import settings_for as _lifecycle_settings_for
from fovea.record import paths
from fovea.settings.resolve import resolve
from fovea.settings.schema import VALID_SYNC_METHODS

EXIT_OK, EXIT_USAGE, EXIT_HANDOFF = 0, 1, 3


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("sync", help="Bring origin/<base> into this branch and push")
    p.add_argument("--finish", action="store_true",
                   help="Complete a resolved merge/rebase, or retry its push")
    p.add_argument("--method", default="", choices=VALID_SYNC_METHODS,
                   help="Override git.sync_method for this run (merge|rebase)")
    runtime.add_session_args(p)


_STATUS_FAILED = "git status failed, so the working tree state is unknown; fix the repository, then run fovea sync again"


def _usage_error(message: str) -> int:
    print(f"sync: {message}", file=sys.stderr)
    return EXIT_USAGE


def _handoff(reason: str, detail: str, base_ref: str, method: str, files: str = "",
             next_command: str = "fovea sync --finish") -> int:
    print(f"handoff={reason}")
    print(f"detail={detail}")
    print(f"files={files}")
    print(f"base={base_ref}")
    print(f"method={method}")
    print(f"next={next_command}")
    return EXIT_HANDOFF


def _last_line(text: str) -> str:
    return (text.strip().splitlines() or ["unknown error"])[-1]


def _resolve_base(worktree: Path) -> str:
    """The open PR's base branch, else the repo default (no PR, `gh` unavailable, mid-rebase)."""
    branch = git.current_branch(worktree) or git.rebasing_branch(worktree)
    if branch:
        base = forge.open_pr_base(git.repo_slug(worktree), branch, cwd=str(worktree))
        if base:
            return base
    return (
        git.remote_default_branch(worktree)
        or git.origin_head_branch(worktree)
        or forge.default_branch(git.repo_slug(worktree), cwd=str(worktree))
    )


def _sync_method(worktree: Path, args: argparse.Namespace) -> str | None:
    """The winning `git.sync_method`, or None when its raw value is invalid.

    Resolution silently drops invalid enum values, so the winning layer's raw
    value is checked here to keep a bad method a precondition error.
    """
    override = getattr(args, "method", "")
    if override:
        return str(override)
    try:
        ctx = runtime.settings_for(worktree, calling_tool=runtime.calling_tool(args), worktree=worktree)
    except git.BaseRefError:
        # No resolvable base config yet; the fetch below can still create origin/<base>.
        ctx = _lifecycle_settings_for(worktree, calling_tool=runtime.calling_tool(args), worktree=worktree)
    found = False
    raw: object = None
    for layer in reversed(ctx.layers):
        if "git.sync_method" in layer.values:
            found = True
            raw = layer.values["git.sync_method"]
            break
    if found:
        method = str(raw) if raw is not None else ""
    else:
        method = str(resolve("git.sync_method", ctx, "merge") or "merge")
    return method if method in VALID_SYNC_METHODS else None


def _record_pushed_head(worktree: Path) -> None:
    """Point the current recorded PR's head at HEAD after this worktree pushes; best-effort."""
    try:
        pr_lc.record_pushed_head(worktree, git.head_sha(worktree))
    except (OSError, ValueError, TypeError):
        pass


def _summary(branch: str, base_ref: str, method: str, worktree: Path) -> str:
    return f"Synced {branch} with {base_ref} ({method}); pushed {git.short_head(worktree)}"


def _reconcile_command(branch: str, method: str) -> str:
    pull = "git pull --rebase" if method == "rebase" else "git pull --no-rebase"
    return f"{pull} origin {shlex.quote(branch)} && fovea sync --method {method}"


def _diverged_from_remote(worktree: Path, branch: str, method: str) -> bool:
    if method == "rebase":
        return git.unseen_remote_commits(worktree, branch)
    return not git.is_ancestor(worktree, f"refs/remotes/origin/{branch}", "HEAD")


def _remote_only_files(worktree: Path, branch: str, method: str) -> str:
    paths = git.remote_only_changed_paths(
        worktree, branch, ignore_cherry_picks=(method == "rebase")
    )
    return ",".join(paths)


def _push_and_report(
    worktree: Path, branch: str, base_ref: str, method: str, expected_oid: str | None
) -> int:
    err = git.push_branch(worktree, branch, method, expected_oid=expected_oid)
    state_path = paths.sync_state_path(worktree)
    if err:
        git.mark_pending_push(worktree, git.head_sha(worktree), state_path=state_path)
        fetched = git.fetch_branch(worktree, branch)
        if fetched == "ok" and _diverged_from_remote(worktree, branch, method):
            return _handoff(
                "push-failed",
                f"{err}; origin/{branch} has commits this branch lacks",
                base_ref, method, _remote_only_files(worktree, branch, method),
                _reconcile_command(branch, method),
            )
        return _handoff("push-failed", err, base_ref, method)
    git.clear_sync_state(worktree, state_path=state_path)
    _record_pushed_head(worktree)
    print(_summary(branch, base_ref, method, worktree))
    return EXIT_OK


def _sync_current_branch(worktree: Path, branch: str, base_ref: str, method: str) -> int:
    """`origin/<base>` is already in HEAD; publish local work or hand off a diverged remote."""
    fetched = git.fetch_branch(worktree, branch)
    state_path = paths.sync_state_path(worktree)
    if fetched == "error":
        return _usage_error(f"git fetch origin {branch} failed")
    if fetched == "absent":
        git.forget_remote_branch(worktree, branch)
    remote_ref = f"refs/remotes/origin/{branch}"
    if fetched == "ok":
        if method == "rebase":
            if git.unseen_remote_commits(worktree, branch):
                return _handoff(
                    "push-failed",
                    f"origin/{branch} has commits this branch lacks; rebasing would overwrite them",
                    base_ref, method, _remote_only_files(worktree, branch, method),
                    _reconcile_command(branch, method),
                )
        elif not git.is_ancestor(worktree, remote_ref, "HEAD"):
            return _handoff(
                "push-failed",
                f"origin/{branch} has commits this branch lacks; reconcile them first",
                base_ref, method, _remote_only_files(worktree, branch, method),
                _reconcile_command(branch, method),
            )
        if git.is_ancestor(worktree, "HEAD", remote_ref):
            git.clear_sync_state(worktree, state_path=state_path)
            print(f"{branch} is up to date with {base_ref}")
            return EXIT_OK
    expected = git.head_sha(worktree, remote_ref) if fetched == "ok" else ""
    lease = expected if method == "rebase" else None
    git.start_sync_state(
        worktree, state_path=state_path, branch=branch, method=method, base_ref=base_ref, lease_oid=lease
    )
    return _push_and_report(worktree, branch, base_ref, method, lease)


def handle(args: argparse.Namespace) -> int:
    if not Path(args.dir).is_dir():
        return _usage_error("not inside a git worktree")
    top = git.toplevel(Path(args.dir))
    if not top:
        return _usage_error("not inside a git worktree")
    worktree = Path(top)
    state_path = paths.sync_state_path(worktree)
    try:
        method = _sync_method(worktree, args)
    except git.BaseRefError as exc:
        return _usage_error(str(exc))
    if method is None:
        return _usage_error("git.sync_method is not one of merge, rebase")
    base = _resolve_base(worktree)
    if not base:
        return _usage_error("cannot resolve the base branch")
    base_ref = f"origin/{base}"
    kind = git.operation_kind(worktree)
    paused = bool(kind) or bool(git.unmerged_paths(worktree))
    finish_method = kind or method
    state = git.read_sync_state(worktree, state_path)

    # A rebase in progress has a detached HEAD, so --finish reads the branch only
    # after the rebase completes.
    if args.finish:
        if paused:
            active_branch = (
                git.rebasing_branch(worktree) if kind == "rebase"
                else git.current_branch(worktree) if kind == "merge"
                else ""
            )
            if (
                not active_branch
                or state.get("branch") != active_branch
                or state.get("method") != kind
            ):
                return _usage_error(
                    "the merge or rebase in progress was not started by fovea sync; "
                    "finish or abort it with git"
                )
            raw_allowed = state.get("allowed_staged")
            if not isinstance(raw_allowed, list) or not all(
                isinstance(path, str) for path in raw_allowed
            ):
                return _usage_error(
                    "sync conflict state is missing its staged-path allowlist; "
                    "abort with git or resolve the operation manually"
                )
            allowed_staged = set(raw_allowed)
        left = git.unmerged_paths(worktree)
        if left:
            return _handoff("unresolved", "unmerged paths remain", base_ref, finish_method, ",".join(left))
        if paused:
            if git.porcelain_status(worktree) is None:
                return _usage_error(_STATUS_FAILED)
            if git.unrelated_changes(worktree, allowed_staged):
                return _usage_error(
                    "working tree has changes outside the conflicted files; commit or stash them, "
                    "then run fovea sync --finish again"
                )
            result = git.finish_operation(worktree, finish_method)
            if result.returncode != 0:
                files = git.unmerged_paths(worktree)
                if files:
                    git.record_conflict_state(worktree, files, state_path=state_path)
                return _handoff("unresolved", _last_line(result.stderr or result.stdout), base_ref,
                                finish_method, ",".join(files))
            git.clear_conflict_state(worktree, state_path=state_path)
    elif paused:
        return _usage_error(
            "a merge or rebase is already in progress; resolve it, then run fovea sync --finish"
        )

    branch = git.current_branch(worktree)
    if not branch:
        return _usage_error("detached HEAD; check out the feature branch")
    if branch == base:
        return _usage_error(f"on the base branch ({base}); run /sync from a feature worktree")

    if args.finish:
        if not paused and not git.unpushed_sync(worktree, branch, base_ref, state_path=state_path):
            return _usage_error(
                "--finish needs a merge or rebase in progress or an unpushed sync; "
                "run fovea sync without it"
            )
        if not paused:
            status = git.porcelain_status(worktree)
            if status is None:
                return _usage_error(_STATUS_FAILED)
            if status:
                return _usage_error(
                    "working tree has uncommitted changes; commit or stash them, "
                    "then run fovea sync --finish again"
                )
        finish_lease: str | None = None
        if state.get("branch") == branch:
            recorded = state.get("method")
            if isinstance(recorded, str) and recorded in VALID_SYNC_METHODS:
                finish_method = recorded
            raw_lease = state.get("lease_oid")
            finish_lease = raw_lease if isinstance(raw_lease, str) else None
        if finish_method == "rebase" and finish_lease is None:
            return _usage_error(
                "no recorded remote OID to lease a rebase push against; "
                "run fovea sync to start a new rebase"
            )
        if not state or state.get("branch") != branch:
            git.start_sync_state(
                worktree, state_path=state_path, branch=branch, method=finish_method, base_ref=base_ref,
                lease_oid=finish_lease,
            )
        return _push_and_report(
            worktree, branch, base_ref, finish_method,
            finish_lease if finish_method == "rebase" else None,
        )

    status = git.porcelain_status(worktree)
    if status is None:
        return _usage_error(_STATUS_FAILED)
    if status:
        return _usage_error("working tree has uncommitted changes; commit or stash them first")
    if not git.fetch_base(worktree, base):
        return _usage_error(f"git fetch origin {base} failed")
    if git.is_ancestor(worktree, base_ref, "HEAD"):
        return _sync_current_branch(worktree, branch, base_ref, method)

    expected: str | None
    if method == "merge":
        git.start_sync_state(worktree, state_path=state_path, branch=branch, method=method, base_ref=base_ref)
        result = git.merge_ref(worktree, base_ref)
        expected = None
    else:
        # The tracking ref can lag the remote, so fetch it before deciding a rebase is safe.
        fetched = git.fetch_branch(worktree, branch)
        if fetched == "error":
            return _usage_error(f"git fetch origin {branch} failed")
        if fetched == "absent":
            # A tracking ref for a branch the remote no longer has would make the lease fail.
            git.forget_remote_branch(worktree, branch)
        if fetched == "ok" and git.unseen_remote_commits(worktree, branch):
            return _handoff(
                "push-failed",
                f"origin/{branch} has commits this branch lacks; rebasing would overwrite them",
                base_ref, method, _remote_only_files(worktree, branch, method),
                _reconcile_command(branch, method),
            )
        expected = git.head_sha(worktree, f"refs/remotes/origin/{branch}") if fetched == "ok" else ""
        git.start_sync_state(
            worktree, state_path=state_path, branch=branch, method=method, base_ref=base_ref, lease_oid=expected
        )
        result = git.rebase_ref(worktree, base_ref)
    if result.returncode != 0:
        files = git.unmerged_paths(worktree)
        if not files:
            git.abort_operation(worktree, method)
            git.clear_sync_state(worktree, state_path=state_path)
            return _usage_error(f"git {method} {base_ref} failed: {_last_line(result.stderr or result.stdout)}")
        git.record_conflict_state(worktree, files, state_path=state_path)
        return _handoff("conflict", f"{method} of {base_ref} conflicts", base_ref, method, ",".join(files))
    return _push_and_report(worktree, branch, base_ref, method, expected)
