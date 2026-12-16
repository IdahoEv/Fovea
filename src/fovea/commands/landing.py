"""Collect the merge-proof facts for one branch from git and the forge; `fovea finish` and `worktree prune` share it."""

from __future__ import annotations

from pathlib import Path

from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git
from fovea.adapters.worktree import landing as probes
from fovea.contracts import PrFacts
from fovea.lifecycle import landing as landing_lc


def collect(worktree: Path, branch: str) -> landing_lc.Facts:
    """Read-only apart from fetching the base ref and the PR's commits."""
    head = git.head_sha(worktree, f"refs/heads/{branch}")
    failed = False
    prs: list[PrFacts] = []
    try:
        prs = forge.find_prs(git.repo_slug(worktree), branch, cwd=str(worktree))
    except (forge.ForgeError, git.GitError, OSError, ValueError):
        failed = True
    chosen = landing_lc.choose_pr(prs)
    base, source = resolve_base(worktree, chosen.base if chosen else "")
    fetched = "skipped"
    merged = probes.UNKNOWN
    if base:
        fetched = "ok" if git.fetch_base(worktree, base) else "failed"
        merged = probes.branch_in_base(worktree, branch, base)
    pr_head = chosen.head if chosen else ""
    relation = probes.head_relation(worktree, head, pr_head) if head else probes.UNKNOWN
    return landing_lc.Facts(
        branch=branch,
        head=head,
        pr=chosen,
        pr_lookup_failed=failed,
        pr_open_other=landing_lc.open_other(prs, chosen),
        base=base,
        base_source=source,
        base_fetch=fetched,
        shallow=probes.is_shallow(worktree),
        merged=merged,
        merge_commit_landed=probes.merge_commit_landed(worktree, chosen.merge_commit if chosen else "", base),
        head_matches=relation,
        local_commits_in_base=probes.local_commits_in_base(worktree, head, relation, base, pr_head),
    )


def resolve_base(worktree: Path, pr_base: str) -> tuple[str, str]:
    """The PR's own base wins over the repo default: a PR merged into a release branch landed correctly even
    though the default branch never saw it. A base deleted after the merge falls back to the default."""
    default = git.default_branch(worktree)
    if not pr_base:
        return default, "default"
    if probes.base_on_remote(worktree, pr_base) is False and default and default != pr_base:
        return default, "default_pr_base_gone"
    return pr_base, "pr"
