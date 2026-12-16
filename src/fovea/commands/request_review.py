"""`fovea request-review`: (re-)request the configured bot review, and optionally a review workflow."""

from __future__ import annotations

import argparse
from pathlib import Path

from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git
from fovea.commands import runtime
from fovea.record import paths
from fovea.settings.resolve import resolve_all

LEVELS = ("copilot", "copilot+claude")


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("request-review", help="(Re-)request the configured bot review on this branch's PR")
    p.add_argument("--pr", type=int, default=None, help="PR number (default: the current branch's PR)")
    p.add_argument("--level", choices=LEVELS, default="copilot", help="copilot+claude also dispatches --workflow")
    p.add_argument("--workflow", default="claude.yml", help="Review workflow for --level copilot+claude")
    p.add_argument("--dir", default=".", help="Working directory (default: current)")


def _bots(values: dict[str, object]) -> list[str]:
    names = sorted({k.split(".")[1] for k in values if k.startswith("reviews.") and k.count(".") == 2})
    bots = [
        str(values.get(f"reviews.{n}.reviewer", "") or "copilot")
        for n in names
        if values.get(f"reviews.{n}.source", n) == "github" and values.get(f"reviews.{n}.enabled", True) is not False
    ]
    return bots or ["copilot"]


def handle(args: argparse.Namespace) -> int:
    cwd = Path(args.dir).resolve()
    worktree = runtime.worktree_of(cwd)
    if worktree is None:
        return runtime.fail(f"{cwd} is not inside a git worktree")
    try:
        values = resolve_all(runtime.settings_for(worktree))
    except git.GitError as exc:
        return runtime.fail(str(exc))
    if values.get("reviews.github.enabled", True) is False or values.get("reviews.github.request", True) is False:
        return runtime.fail("blocked: reviews.github.enabled or reviews.github.request is false")
    repo = git.repo_slug(worktree)
    requested: list[str] = []
    try:
        number = args.pr
        if number is None:
            gitdir = paths.git_dir(worktree)
            branch = paths.current_branch(gitdir) if gitdir is not None else ""
            if not branch:
                return runtime.fail("no branch is checked out; pass --pr")
            found = forge.find_pr(repo, branch, cwd=str(worktree))
            if found is None or found.state != "open":
                return runtime.fail(f"no open PR for branch {branch}; pass --pr")
            number = found.number
        for bot in _bots(values):
            forge.request_review(repo, number, bot, cwd=str(worktree))
            requested.append(bot)
        if args.level == "copilot+claude":
            forge.dispatch_review_workflow(repo, args.workflow, number, cwd=str(worktree))
    except forge.ForgeError as exc:
        if requested:
            print(f"review_requested={','.join(requested)}")
        return runtime.fail(f"blocked: {exc}")
    print(f"pr_number={number}")
    print(f"review_requested={','.join(requested)}")
    return 0
