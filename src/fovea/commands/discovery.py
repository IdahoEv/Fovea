"""Worktrees of known projects that no workstream record covers (B12)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.contracts import WorktreeFacts
from fovea.record import paths, query
from fovea.record.query import HostState

ListWorktrees = Callable[[str, str], tuple[WorktreeFacts, ...]]


def _list(repo: str, default: str) -> tuple[WorktreeFacts, ...]:
    return git.list_worktrees(repo, git_dirs=False, default=default)


def _real(path: str) -> str:
    return str(Path(path).resolve())


def _has_record(where: Path) -> bool:
    try:
        return query.read_workstream(where) is not None
    except query.UnreadableRecord:
        return True


def unlinked_worktrees(
    host: HostState,
    *,
    root: Path | None = None,
    list_worktrees: ListWorktrees = _list,
    default_branch: Callable[[str], str] = git.default_branch,
) -> list[dict[str, Any]]:
    """One entry per existing worktree with no workstream record (`.workstream.json` or legacy chain), skipping each repo's main checkout and any
    checkout of its default branch, where deploy clones live."""
    recorded = {_real(w.path) for w in host.workstreams if w.path}
    found: list[dict[str, Any]] = []
    for repo in query.known_repos(host, root):
        if not Path(repo).is_dir():
            continue
        base = default_branch(repo)
        checkouts = list_worktrees(repo, base)
        project = paths.repo_slug(Path(repo))
        for wt in checkouts:
            where = Path(wt.path)
            if wt.is_main or (wt.branch and wt.branch == base) or not where.is_dir():
                continue
            if _real(wt.path) in recorded or _has_record(where):
                continue
            found.append({"path": wt.path, "branch": wt.branch, "repo": repo, "project": project})
    return found
