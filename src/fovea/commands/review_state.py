"""`fovea review-state`: print the review-rounds status line for this workstream and its PR."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path
from typing import Any

from fovea.adapters.forge import github_pr
from fovea.adapters.forge.github import ForgeError
from fovea.adapters.worktree import git
from fovea.commands import review_bots, runtime
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve_all
from fovea.telemetry import query as telemetry_query
from fovea.ui import review_rounds

SETUP_ERROR = 5
_GH_ERRORS = (ForgeError, OSError, subprocess.SubprocessError)


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("review-state", help="Print the local and bot review rounds")
    p.add_argument("--pr", default="", help="PR number (default: this branch's PR)")
    p.add_argument("--local", default="", metavar="N[*]", help="Local rounds to print instead of telemetry's")
    p.add_argument("--bare", action="store_true", help="Print without the 'Code Review Rounds:' prefix")


def _workstream_id(worktree: Path) -> str:
    try:
        read = query.read_workstream(worktree)
    except (query.UnreadableRecord, RecordError, ValueError):
        return ""
    return str(read.record.get("id") or "") if read else ""


def _local_rounds(worktree: Path, values: dict[str, Any]) -> str:
    workstream_id = _workstream_id(worktree)
    if not workstream_id:
        return review_rounds.local_rounds([])
    log_dir = runtime.telemetry_log_dir(values)
    return review_rounds.local_rounds(
        telemetry_query.events(log_dir, "review.state", workstream_id=workstream_id)
    )


def _current_pr(cwd: str) -> str:
    try:
        return github_pr.current_number(cwd=cwd)
    except _GH_ERRORS:
        return ""


def _bot_rounds(pr: str, providers: list[review_bots.BotProvider], cwd: str) -> list[str]:
    owner, name = github_pr.owner_and_name(cwd=cwd)
    return review_rounds.bot_rounds(
        providers,
        github_pr.reviews(owner, name, pr, cwd=cwd),
        github_pr.review_request_events(owner, name, pr, cwd=cwd),
        github_pr.head_committed_at(pr, cwd=cwd),
    )


def handle(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    worktree = runtime.worktree_of(cwd)
    if worktree is None:
        return runtime.fail(f"{cwd} is not inside a git worktree", SETUP_ERROR)
    try:
        values = resolve_all(runtime.settings_for(cwd))
        providers = [provider for provider, _ in review_bots.enabled_providers(values)]
        local = args.local or _local_rounds(worktree, values)
        pr = args.pr or _current_pr(str(cwd))
        bots = _bot_rounds(pr, providers, str(cwd)) if pr else []
    except (runtime.BaseRefError, git.GitError, review_bots.ProviderError, *_GH_ERRORS) as exc:
        return runtime.fail(str(exc), SETUP_ERROR)
    print(review_rounds.status_line(local, bots, bare=args.bare))
    return 0
