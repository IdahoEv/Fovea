"""Git probes behind the merge proof: what reached `origin/<base>`, and what the local branch holds beyond its PR."""

from __future__ import annotations

from pathlib import Path

from fovea.adapters import exec as ex
from fovea.adapters.worktree import git

YES, NO, UNKNOWN = "yes", "no", "unknown"


def _git(cwd: str | Path, *args: str) -> ex.CommandResult:
    return ex.run(["git", *args], cwd=str(cwd))


def _git_out(cwd: str | Path, *args: str) -> str:
    res = _git(cwd, *args)
    return res.stdout.strip() if res.returncode == 0 else ""


def remote_base(base: str) -> str:
    """Full ref path: a same-named tag would outrank a bare name in git's disambiguation."""
    return f"refs/remotes/origin/{base}"


def is_shallow(cwd: str | Path) -> bool:
    return _git_out(cwd, "rev-parse", "--is-shallow-repository") == "true"


def has_commit(cwd: str | Path, sha: str) -> bool:
    return _git(cwd, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def ensure_commit(cwd: str | Path, sha: str) -> bool:
    """Whether the commit is available locally, fetching it once when it is not."""
    if not has_commit(cwd, sha):
        _git(cwd, "fetch", "--quiet", "origin", sha)
    return has_commit(cwd, sha)


def base_on_remote(cwd: str | Path, base: str) -> bool | None:
    """None when the remote can't be asked: only exit 2 means the branch is gone."""
    res = _git(cwd, "ls-remote", "--exit-code", "--heads", "origin", f"refs/heads/{base}")
    if res.returncode == 0:
        return True
    return False if res.returncode == 2 else None


def branch_in_base(cwd: str | Path, branch: str, base: str) -> str:
    """Whether the branch tip is an ancestor of `origin/<base>`; `unknown` without a base ref."""
    if not git.rev_verify(cwd, remote_base(base)):
        return UNKNOWN
    return YES if git.is_ancestor(cwd, f"refs/heads/{branch}", remote_base(base)) else NO


def head_relation(cwd: str | Path, head: str, pr_head: str) -> str:
    """The local tip against the PR head by ancestry: same, behind, ahead, diverged, or unknown.
    Only ahead and diverged hold local work the PR never saw."""
    if not pr_head:
        return UNKNOWN
    if head == pr_head:
        return "same"
    if not ensure_commit(cwd, pr_head):
        return UNKNOWN
    if git.is_ancestor(cwd, head, pr_head):
        return "behind"
    if git.is_ancestor(cwd, pr_head, head):
        return "ahead"
    return "diverged"


def local_commits_in_base(cwd: str | Path, head: str, relation: str, base: str, pr_head: str) -> str:
    """For an ahead or diverged tip: whether every commit beyond the PR head is already on `origin/<base>`,
    by ancestry or `git cherry` patch equivalence. Empty for any other relation."""
    if relation not in ("ahead", "diverged"):
        return ""
    ref = remote_base(base)
    if not git.rev_verify(cwd, ref):
        return UNKNOWN
    if git.is_ancestor(cwd, head, ref):
        return YES
    # `git cherry` skips merge commits, so a local merge with conflict edits would otherwise look empty.
    merges = _git(cwd, "rev-list", "--merges", "-n", "1", head, f"^{ref}", *([f"^{pr_head}"] if pr_head else []))
    if merges.returncode != 0:
        return UNKNOWN
    if merges.stdout.strip():
        return NO
    cherry = _git(cwd, "cherry", ref, head, *([pr_head] if pr_head else []))
    if cherry.returncode != 0:
        return UNKNOWN
    return NO if any(line.startswith("+") for line in cherry.stdout.splitlines()) else YES


def merge_commit_landed(cwd: str | Path, merge_commit: str, base: str) -> str:
    """Whether the PR's merge commit is an ancestor of `origin/<base>`: the question squash and rebase merges
    answer, since their branch ref never is."""
    if not (merge_commit and base) or not git.rev_verify(cwd, remote_base(base)):
        return UNKNOWN
    if not ensure_commit(cwd, merge_commit):
        return UNKNOWN
    return YES if git.is_ancestor(cwd, merge_commit, remote_base(base)) else NO


def locked_paths(cwd: str | Path) -> set[str]:
    paths: set[str] = set()
    path = ""
    for line in [*_git_out(cwd, "worktree", "list", "--porcelain").splitlines(), ""]:
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line.startswith("locked") and path:
            paths.add(path)
    return paths


def pull_ff_only(cwd: str | Path, base: str) -> str:
    """"" once the checkout holds `origin/<base>`, else git's failure text. Pulls the named base, not whatever
    upstream the checked-out branch happens to track."""
    res = _git(cwd, "pull", "--ff-only", "origin", base)
    if res.returncode == 0:
        return ""
    return (res.stderr.strip().splitlines() or ["git pull --ff-only failed"])[-1]


def delete_branch_at(cwd: str | Path, branch: str, tip: str) -> str:
    """Delete a branch only while it still sits at `tip` (the tip the merge proof covered); "" on success or
    when already gone, else the failure text."""
    if not git.branch_exists(cwd, branch):
        return ""
    held = next((w.path for w in git.list_worktrees(cwd, git_dirs=False) if w.branch == branch), "")
    if held:
        return f"checked out at {held}"
    res = _git(cwd, "update-ref", "-d", f"refs/heads/{branch}", tip)
    if res.returncode != 0:
        return (res.stderr.strip().splitlines() or ["git update-ref -d failed"])[-1]
    _git(cwd, "config", "--remove-section", f"branch.{branch}")
    return ""


def ahead_of_upstream(cwd: str | Path) -> int | None:
    """Commits the checked-out branch has beyond its upstream; None when there is no upstream or git can't say."""
    res = _git(cwd, "rev-list", "--count", "@{upstream}..HEAD")
    return int(res.stdout.strip()) if res.returncode == 0 and res.stdout.strip().isdigit() else None
