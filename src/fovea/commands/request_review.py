"""`fovea request-review`: (re-)request the configured bot review, and optionally a review workflow."""

from __future__ import annotations

import argparse
from pathlib import Path

from fovea.adapters.forge import github as forge
from fovea.adapters.forge import github_pr
from fovea.adapters.worktree import git
from fovea.commands import review_bots, runtime
from fovea.record import paths
from fovea.settings.resolve import resolve_all
from fovea.ui import review_rounds

LEVELS = ("bots", "bots+claude")


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("request-review", help="(Re-)request the configured bot review on this branch's PR")
    p.add_argument("--pr", type=int, default=None, help="PR number (default: the current branch's PR)")
    p.add_argument("--level", choices=LEVELS, default="bots", help="bots+claude also dispatches --workflow")
    p.add_argument("--workflow", default="claude.yml", help="Review workflow for --level bots+claude")
    p.add_argument("--if-idle", action="store_true", help="Skip providers that already have a review waiting")
    p.add_argument("--dir", default=".", help="Working directory (default: current)")


def handle(args: argparse.Namespace) -> int:
    cwd = Path(args.dir).resolve()
    worktree = runtime.worktree_of(cwd)
    if worktree is None:
        return runtime.fail(f"{cwd} is not inside a git worktree")
    try:
        values = resolve_all(runtime.settings_for(worktree))
        configs = review_bots.enabled_reviews(values)
        all_configs = review_bots.github_reviews(values)
    except (git.GitError, review_bots.ProviderError) as exc:
        return runtime.fail(str(exc))
    if not configs:
        return runtime.fail("blocked: no enabled review-bot provider")
    requestable: list[review_bots.ReviewConfig] = []
    seen: set[str] = set()
    for config in all_configs:
        provider = config.provider
        if (
            config.request
            and config.trigger == "request"
            and provider is not None
            and provider.request_method != "none"
            and provider.name not in seen
        ):
            seen.add(provider.name)
            requestable.append(config)
    if not requestable:
        if all(not config.request for config in all_configs):
            keys = ", ".join(f"reviews.{config.name}.request" for config in all_configs if not config.request)
            return runtime.fail(f"blocked: {keys} is false")
        if all(config.provider is None or config.provider.request_method == "none" for config in all_configs):
            return runtime.fail("blocked: no enabled review provider has a request action")
        reasons: list[str] = []
        for config in all_configs:
            if not config.request:
                reasons.append(f"reviews.{config.name}.request is false")
            elif config.trigger == "push":
                reasons.append(f"reviews.{config.name}.trigger is push; the review runs on every push")
            elif config.trigger == "open":
                reasons.append(f"reviews.{config.name}.trigger is open; the review runs when the PR opens")
            elif config.provider is None:
                reasons.append(f"reviews.{config.name}.reviewer is empty")
            else:
                reasons.append(f"reviews.{config.name}.reviewer has no request action")
        return runtime.fail("blocked: " + "; ".join(reasons))
    repo = git.repo_slug(worktree)
    requested: list[str] = []
    waiting: list[str] = []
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
        reviews_list: list[dict[str, object]] = []
        timeline: list[dict[str, object]] = []
        head_at = ""
        if args.if_idle:
            owner, name = repo.split("/", 1)
            reviews_list = github_pr.reviews(owner, name, str(number), cwd=str(worktree))
            timeline = github_pr.review_request_events(owner, name, str(number), cwd=str(worktree))
            head_at = github_pr.head_committed_at(str(number), cwd=str(worktree))
        for config in requestable:
            assert config.provider is not None
            if args.if_idle and review_rounds.is_in_flight(config.provider, reviews_list, timeline, head_at):
                waiting.append(config.provider.name)
                continue
            if review_bots.request_provider(repo, number, config.provider, cwd=str(worktree)):
                requested.append(config.provider.name)
        if args.level == "bots+claude":
            forge.dispatch_review_workflow(repo, args.workflow, number, cwd=str(worktree))
    except forge.ForgeError as exc:
        if requested:
            print(f"review_requested={','.join(requested)}")
        return runtime.fail(f"blocked: {exc}")
    print(f"pr_number={number}")
    if waiting:
        print(f"review_waiting={','.join(waiting)}")
    if requested or not args.if_idle:
        print(f"review_requested={','.join(requested)}")
    return 0
