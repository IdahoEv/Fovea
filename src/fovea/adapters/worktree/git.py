"""Git facts and plumbing for worktrees and branches."""

from __future__ import annotations

import re
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.contracts import RepoFacts, WorktreeFacts

_REMOTE_SLUG_RE = re.compile(r"(?:[:/])([^/:]+)/([^/]+?)(?:\.git)?/?$")


def _git(cwd: str | Path, *args: str) -> ex.CommandResult:
    return ex.run(["git", *args], cwd=str(cwd))


def _git_out(cwd: str | Path, *args: str) -> str:
    res = _git(cwd, *args)
    return res.stdout.strip() if res.returncode == 0 else ""


def slug_from_remote_url(url: str) -> str:
    m = _REMOTE_SLUG_RE.search(url.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else ""


def toplevel(cwd: str | Path) -> str:
    return _git_out(cwd, "rev-parse", "--show-toplevel")


def repo_slug(cwd: str | Path, remote: str = "origin") -> str:
    return slug_from_remote_url(_git_out(cwd, "remote", "get-url", remote))


def default_branch(cwd: str | Path, remote: str = "origin") -> str:
    ref = _git_out(cwd, "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD")
    if ref.startswith(f"{remote}/"):
        return ref.removeprefix(f"{remote}/")
    for candidate in ("main", "master"):
        if _git(cwd, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}/{candidate}").returncode == 0:
            return candidate
        if _git(cwd, "rev-parse", "--verify", "--quiet", f"refs/heads/{candidate}").returncode == 0:
            return candidate
    return "main"


def base_ref(cwd: str | Path, remote: str = "origin") -> str:
    branch = default_branch(cwd, remote)
    remote_ref = f"{remote}/{branch}"
    if _git(cwd, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote_ref}").returncode == 0:
        return remote_ref
    return branch


def show_file(cwd: str | Path, ref: str, path: str) -> str | None:
    res = _git(cwd, "show", f"{ref}:{path}")
    return res.stdout if res.returncode == 0 else None


def repo_facts(cwd: str | Path) -> RepoFacts | None:
    root = toplevel(cwd)
    if not root:
        return None
    git_dir = _git_out(root, "rev-parse", "--absolute-git-dir")
    common = _git_out(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    branch = _git_out(root, "branch", "--show-current")
    dirty = bool(_git_out(root, "status", "--porcelain"))
    return RepoFacts(
        root=root,
        common_dir=common,
        git_dir=git_dir,
        repo=repo_slug(root),
        branch=branch,
        default_branch=default_branch(root),
        dirty=dirty,
    )


def head_sha(cwd: str | Path, ref: str = "HEAD") -> str:
    return _git_out(cwd, "rev-parse", ref)


def list_worktrees(cwd: str | Path) -> tuple[WorktreeFacts, ...]:
    out = _git_out(cwd, "worktree", "list", "--porcelain")
    common = _git_out(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    facts: list[WorktreeFacts] = []
    path = ""
    branch = ""
    for line in [*out.splitlines(), ""]:
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line.startswith("branch "):
            branch = line.removeprefix("branch refs/heads/")
        elif not line and path:
            git_dir = _git_out(path, "rev-parse", "--absolute-git-dir") if Path(path).is_dir() else ""
            facts.append(
                WorktreeFacts(
                    path=path,
                    branch=branch,
                    git_dir=git_dir,
                    common_dir=common,
                    is_main=bool(git_dir) and git_dir == common,
                )
            )
            path = ""
            branch = ""
    return tuple(facts)


class GitError(Exception):
    pass


def main_worktree(cwd: str | Path) -> str:
    """Path of the repository's main checkout (first entry of `git worktree list`)."""
    for line in _git_out(cwd, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            return line.removeprefix("worktree ")
    return ""


def fetch(cwd: str | Path, remote: str = "origin") -> bool:
    return _git(cwd, "fetch", "--quiet", remote).returncode == 0


def branch_exists(cwd: str | Path, branch: str) -> bool:
    return _git(cwd, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0


def add_worktree(cwd: str | Path, path: str | Path, branch: str, start_point: str) -> None:
    if branch_exists(cwd, branch):
        res = _git(cwd, "worktree", "add", str(path), branch)
    else:
        res = _git(cwd, "worktree", "add", "-b", branch, str(path), start_point)
    if res.returncode != 0:
        raise GitError(f"git worktree add failed: {res.stderr.strip()}")


def remove_worktree(cwd: str | Path, path: str | Path, *, force: bool = False) -> None:
    args = ["worktree", "remove", str(path)] + (["--force"] if force else [])
    res = _git(cwd, *args)
    if res.returncode != 0:
        raise GitError(f"git worktree remove failed: {res.stderr.strip()}")


def push(cwd: str | Path, branch: str, remote: str = "origin") -> None:
    res = _git(cwd, "push", "--set-upstream", remote, f"HEAD:refs/heads/{branch}")
    if res.returncode != 0:
        raise GitError(f"git push failed: {res.stderr.strip() or res.stdout.strip()}")
