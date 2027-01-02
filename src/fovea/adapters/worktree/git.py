"""Git facts and plumbing for worktrees and branches."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex
from fovea.contracts import RepoFacts, TreeState, TreeSync, WorktreeFacts
from fovea.remote_url import repo_key

_REMOTE_PROBE_TIMEOUT = 15
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _git(cwd: str | Path, *args: str) -> ex.CommandResult:
    return ex.run(["git", *args], cwd=str(cwd))


def _git_out(cwd: str | Path, *args: str) -> str:
    res = _git(cwd, *args)
    return res.stdout.strip() if res.returncode == 0 else ""


def slug_from_remote_url(url: str) -> str:
    return repo_key(url)


def tree_sync(cwd: str | Path, *, timeout: float = 2.0) -> TreeSync:
    """One `git status` call, without taking the index lock other git commands may be waiting for."""
    try:
        res = ex.run(
            ["git", "--no-optional-locks", "status", "--porcelain=v2", "--branch"],
            cwd=str(cwd), timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return TreeSync(readable=False)
    if res.returncode != 0:
        return TreeSync(readable=False)
    dirty, ahead, behind, tracked = False, 0, 0, False
    for line in res.stdout.splitlines():
        if line.startswith("# branch.ab "):
            _, _, plus, minus = line.split()
            ahead, behind, tracked = int(plus), -int(minus), True
        elif not line.startswith("#"):
            dirty = True
    return TreeSync(readable=True, dirty=dirty, ahead=ahead, behind=behind, tracked=tracked)


def toplevel(cwd: str | Path) -> str:
    return _git_out(cwd, "rev-parse", "--show-toplevel")


def is_bare(cwd: str | Path) -> bool:
    return _git_out(cwd, "rev-parse", "--is-bare-repository") == "true"


def repo_slug(cwd: str | Path, remote: str = "origin") -> str:
    for url in _git_out(cwd, "config", "--get-all", f"remote.{remote}.url").splitlines():
        key = slug_from_remote_url(url)
        if key:
            return key
    return ""


def is_bare_layout(cwd: str | Path) -> bool:
    """`core.bare`, which a linked checkout of a bare repository reports and `is_bare` does not."""
    return _git_out(cwd, "config", "--type=bool", "--get", "core.bare") == "true"


def _bare_default_branch(cwd: str | Path, remote: str = "origin") -> str:
    if not is_bare_layout(cwd):
        return ""
    common = _git_out(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        return ""
    branch = _git_out(common, "symbolic-ref", "--short", "HEAD")
    if not branch:
        return ""
    refs = (f"refs/heads/{branch}", f"refs/remotes/{remote}/{branch}")
    if not any(_git(cwd, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode == 0 for ref in refs):
        return ""
    return branch


def default_branch(cwd: str | Path, remote: str = "origin") -> str:
    bare = _bare_default_branch(cwd, remote)
    if bare:
        return bare
    ref = _git_out(cwd, "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD")
    if ref.startswith(f"{remote}/"):
        return ref.removeprefix(f"{remote}/")
    candidates = {name: (f"refs/remotes/{remote}/{name}", f"refs/heads/{name}") for name in ("main", "master")}
    found = set(
        _git_out(cwd, "for-each-ref", "--format=%(refname)", *(r for pair in candidates.values() for r in pair))
        .splitlines()
    )
    return next((name for name, pair in candidates.items() if found.intersection(pair)), "main")


def branch_ref(cwd: str | Path, branch: str, remote: str = "origin") -> str:
    """The named branch's ref, preferring `<remote>/<branch>`, verified to name a commit; raises
    BaseRefError when none does."""
    remote_ref = f"{remote}/{branch}"
    if _git(cwd, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote_ref}^{{commit}}").returncode == 0:
        return remote_ref
    local_ref = f"refs/heads/{branch}"
    if _git(cwd, "rev-parse", "--verify", "--quiet", f"{local_ref}^{{commit}}").returncode == 0:
        return local_ref
    raise BaseRefError(f"cannot resolve base branch '{branch}' (no {remote_ref} or local {branch} commit)")


def base_ref(cwd: str | Path, remote: str = "origin") -> str:
    """The base branch's ref, verified to name a commit; raises BaseRefError when none does."""
    return branch_ref(cwd, default_branch(cwd, remote), remote)


def show_file(cwd: str | Path, ref: str, path: str) -> str | None:
    res = _git(cwd, "show", f"{ref}:{path}")
    return res.stdout if res.returncode == 0 else None


def repo_facts(cwd: str | Path) -> RepoFacts | None:
    paths = _git_out(
        cwd, "rev-parse", "--show-toplevel", "--absolute-git-dir", "--path-format=absolute", "--git-common-dir"
    ).splitlines()
    if len(paths) != 3:
        return None
    root, git_dir, common = paths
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


def changed_paths(cwd: str | Path) -> list[str] | None:
    """Uncommitted and untracked paths, or None when git can't say."""
    res = _git(cwd, "status", "--porcelain", "--untracked-files=all")
    if res.returncode != 0:
        return None
    return [line[3:] for line in res.stdout.splitlines() if len(line) > 3]


def _outdated_by(cwd: str | Path, sha: str, upstream: str, branch: str) -> bool:
    """Whether this branch's own remote has moved past `sha`, by new commits or a rewrite."""
    if not branch or not upstream.endswith(f"/{branch}"):
        return False
    return _git(cwd, "merge-base", "--is-ancestor", upstream, sha).returncode != 0


def tree_state(cwd: str | Path, pr_head: str = "") -> TreeState | None:
    """None outside a git checkout. Compares with the PR head when it's known locally, else the upstream."""
    if not toplevel(cwd):
        return None
    status = _git(cwd, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all")
    if status.returncode != 0:
        return TreeState(readable=False)
    lines = status.stdout.splitlines()
    untracked = sum(line.startswith("??") for line in lines)
    state = TreeState(branch=_git_out(cwd, "branch", "--show-current"), changed=len(lines) - untracked,
                      untracked=untracked)
    upstream = _git_out(cwd, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    known = bool(_SHA_RE.match(pr_head)) and _git(
        cwd, "rev-parse", "--verify", "--quiet", f"{pr_head}^{{commit}}").returncode == 0
    if known and not _outdated_by(cwd, pr_head, upstream, state.branch):
        ref, label = pr_head, f"PR head {pr_head[:7]}"
    else:
        ref = label = upstream
    counts = _git_out(cwd, "rev-list", "--left-right", "--count", f"{ref}...HEAD").split() if ref else []
    if len(counts) != 2:
        return state
    return replace(state, behind=int(counts[0]), ahead=int(counts[1]), compared_with=label)


def head_sha(cwd: str | Path, ref: str = "HEAD") -> str:
    return _git_out(cwd, "rev-parse", ref)


def _worktree_entries(cwd: str | Path) -> list[tuple[str, str, bool]]:
    """`(path, branch, bare)` for each `git worktree list` entry, in git's order."""
    entries: list[tuple[str, str, bool]] = []
    path, branch, bare = "", "", False
    for line in [*_git_out(cwd, "worktree", "list", "--porcelain").splitlines(), ""]:
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line.startswith("branch "):
            branch = line.removeprefix("branch refs/heads/")
        elif line == "bare":
            bare = True
        elif not line and path:
            entries.append((path, branch, bare))
            path, branch, bare = "", "", False
    return entries


def _primary(entries: list[tuple[str, str, bool]], cwd: str | Path, default: str = "") -> int | None:
    """Index of the main checkout. A bare repository has none of its own and git lists its worktrees in name
    order, so there the main checkout is the one on the default branch (`<project>/main`)."""
    checkouts = [i for i, (_, _, bare) in enumerate(entries) if not bare]
    if not checkouts:
        return None
    if entries[0][2]:
        branch = default or default_branch(cwd)
        on_default = [i for i in checkouts if entries[i][1] == branch]
        return on_default[0] if on_default else None
    return checkouts[0]


def list_worktrees(cwd: str | Path, *, git_dirs: bool = True, default: str = "") -> tuple[WorktreeFacts, ...]:
    """Checkouts only: a bare repository's own entry is not a worktree anyone works in. Without `git_dirs`
    each entry's `git_dir` is left empty, saving one `git` call per worktree. `default` is the default
    branch when the caller already knows it."""
    common = _git_out(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    entries = _worktree_entries(cwd)
    primary = _primary(entries, cwd, default)
    facts: list[WorktreeFacts] = []
    for index, (path, branch, bare) in enumerate(entries):
        if bare:
            continue
        git_dir = _git_out(path, "rev-parse", "--absolute-git-dir") if git_dirs and Path(path).is_dir() else ""
        facts.append(
            WorktreeFacts(path=path, branch=branch, git_dir=git_dir, common_dir=common, is_main=index == primary)
        )
    return tuple(facts)


class GitError(Exception):
    pass


class BaseRefError(GitError):
    pass


class NoMainCheckoutError(GitError):
    """No main checkout to anchor settings, placement, or sessions; the message gives setup steps."""


def main_worktree(cwd: str | Path) -> str:
    """Path of the repository's main checkout; new worktrees go beside it, so a bare-repo layout
    (`<project>/.git` plus `<project>/main`) keeps them inside `<project>`. Raises
    NoMainCheckoutError when there is no default-branch checkout to anchor the work."""
    entries = _worktree_entries(cwd)
    if not entries:
        raise NoMainCheckoutError(f"{cwd} is not inside a git repository")
    primary = _primary(entries, cwd)
    if primary is not None:
        return entries[primary][0]
    bare = _git_out(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir") or entries[0][0]
    branch = default_branch(bare) or "main"
    bare_path = Path(bare)
    if bare_path.name in (".git", ".bare"):
        project = bare_path.parent
    elif bare_path.name.endswith(".git"):
        project = bare_path.parent / bare_path.name.removesuffix(".git")
    else:
        raise NoMainCheckoutError(
            f"{bare} is a bare repository with no checkout of the default branch ({branch}); "
            "Fovea places checkouts only beside a bare repository named .git, .bare, or *.git"
        )
    target = project / branch
    remote_ref = f"refs/remotes/origin/{branch}"
    if branch_exists(bare, branch):
        command = f"git -C {shlex.quote(bare)} worktree add {shlex.quote(str(target))} {shlex.quote(branch)}"
    elif _git(bare, "rev-parse", "--verify", "--quiet", f"{remote_ref}^{{commit}}").returncode == 0:
        command = (
            f"git -C {shlex.quote(bare)} worktree add --track -b {shlex.quote(branch)} "
            f"{shlex.quote(str(target))} {shlex.quote(remote_ref)}"
        )
    else:
        raise NoMainCheckoutError(
            f"{bare} is a bare repository with no default branch ({branch}); "
            "push or fetch one into it before running Fovea"
        )
    raise NoMainCheckoutError(
        f"{bare} is a bare repository with no checkout of the default branch ({branch}); "
        f"create one before running Fovea: `{command}`"
    )


def fetch(cwd: str | Path, remote: str = "origin") -> bool:
    return _git(cwd, "fetch", "--quiet", remote).returncode == 0


def local_branches(cwd: str | Path) -> list[str]:
    return _git_out(cwd, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()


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


def worktree_includes(cwd: str | Path) -> list[str]:
    """Ignored, untracked files that `.worktreeinclude` names."""
    if not (Path(cwd) / ".worktreeinclude").is_file():
        return []
    res = _git(cwd, "ls-files", "-z", "--others", "--ignored", "--exclude-from=.worktreeinclude")
    named = [p for p in res.stdout.split("\0") if p]
    if not named:
        return []
    # Intersected rather than passed to `check-ignore`: a large match set overflows argv.
    ignored = set(_git(cwd, "ls-files", "-z", "--others", "--ignored", "--exclude-standard").stdout.split("\0"))
    return [p for p in named if p in ignored]


def mark_hook_branch(cwd: str | Path, branch: str) -> None:
    """Git drops this setting along with the branch, so the mark cannot outlive it."""
    _git(cwd, "config", f"branch.{branch}.foveahook", "true")


def delete_hook_branch(cwd: str | Path, branch: str) -> None:
    """Delete `branch` only if a hook created it and git considers it merged."""
    if _git_out(cwd, "config", "--get", f"branch.{branch}.foveahook") == "true":
        _git(cwd, "branch", "-d", branch)


def push(cwd: str | Path, branch: str, remote: str = "origin") -> None:
    res = _git(cwd, "push", "--set-upstream", remote, f"HEAD:refs/heads/{branch}")
    if res.returncode != 0:
        raise GitError(f"git push failed: {res.stderr.strip() or res.stdout.strip()}")


def current_branch(cwd: str | Path) -> str:
    return _git_out(cwd, "symbolic-ref", "--short", "-q", "HEAD")


def rev_verify(cwd: str | Path, rev: str) -> bool:
    return _git(cwd, "rev-parse", "-q", "--verify", rev).returncode == 0


def is_ancestor(cwd: str | Path, ancestor: str, descendant: str = "HEAD") -> bool:
    return _git(cwd, "merge-base", "--is-ancestor", ancestor, descendant).returncode == 0


def _path_under(cwd: str | Path, rel: str) -> Path:
    path = Path(rel)
    return path if path.is_absolute() else Path(cwd) / path


def rebasing_branch(cwd: str | Path) -> str:
    """The branch a rebase in progress will land on, or "" when no rebase is running."""
    for sub in ("rebase-merge", "rebase-apply"):
        path = _path_under(cwd, _git_out(cwd, "rev-parse", "--git-path", f"{sub}/head-name"))
        if path.is_file():
            return path.read_text(encoding="utf-8").strip().removeprefix("refs/heads/")
    return ""


def origin_head_branch(cwd: str | Path, remote: str = "origin") -> str:
    """`refs/remotes/<remote>/HEAD`'s branch, unprefixed, or "" when it is not recorded locally."""
    ref = _git_out(cwd, "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD")
    return ref.removeprefix(f"{remote}/") if ref.startswith(f"{remote}/") else ""


def remote_default_branch(cwd: str | Path, remote: str = "origin") -> str:
    """The branch `<remote>`'s HEAD names, or "" when it cannot say.

    `ls-remote --symref` is machine-readable; `remote show` output is localized.
    """
    try:
        res = ex.run(["git", "ls-remote", "--symref", remote, "HEAD"], cwd=str(cwd), timeout=_REMOTE_PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return ""
    if res.returncode != 0:
        return ""
    for line in res.stdout.splitlines():
        if line.startswith("ref: ") and line.endswith("\tHEAD"):
            return line.removeprefix("ref: ").removesuffix("\tHEAD").removeprefix("refs/heads/")
    return ""


def operation_kind(cwd: str | Path) -> str:
    """The merge/rebase in progress, from git state; "" when none is."""
    if rev_verify(cwd, "MERGE_HEAD"):
        return "merge"
    for sub in ("rebase-merge", "rebase-apply"):
        path = _git_out(cwd, "rev-parse", "--git-path", sub)
        if path and _path_under(cwd, path).is_dir():
            return "rebase"
    return ""


def unmerged_paths(cwd: str | Path) -> list[str]:
    return [line for line in _git_out(cwd, "diff", "--name-only", "--diff-filter=U").splitlines() if line]


def porcelain_status(cwd: str | Path) -> str | None:
    """Raw `git status --porcelain`, or None when git could not report the state."""
    # Raw stdout: stripping would eat the leading space of an unstaged (" M") first line.
    res = _git(cwd, "status", "--porcelain")
    return res.stdout if res.returncode == 0 else None


def _staged_paths(cwd: str | Path) -> list[str]:
    res = _git(cwd, "diff", "--cached", "--name-only", "--no-renames", "-z")
    if res.returncode != 0:
        return []
    return [path for path in res.stdout.split("\0") if path]


def unrelated_changes(cwd: str | Path, allowed_staged: set[str] | None = None) -> bool:
    """Untracked or unstaged edits; with `allowed_staged`, staged paths outside it.

    A merge or rebase stages its clean changes alongside the unmerged conflicts, so callers
    pass the paths that were staged when the operation paused.
    """
    status = porcelain_status(cwd)
    if status is None:
        return True
    for line in status.splitlines():
        if line[:2] == "??" or (len(line) > 1 and line[1] != " "):
            return True
    if allowed_staged is None:
        return False
    return any(path not in allowed_staged for path in _staged_paths(cwd))


def read_sync_state(state_path: Path) -> dict[str, Any]:
    """The sync state at `state_path`, or {} when absent or unreadable."""
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _reject_symlinked_state_path(path: Path) -> None:
    for node in path.parents:
        if node.is_symlink():
            raise OSError(f"{node} is a symlink")


def _write_sync_state(state_path: Path, state: dict[str, Any]) -> None:
    _reject_symlinked_state_path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlinked_state_path(state_path)
    fd, tmp = tempfile.mkstemp(dir=state_path.parent, prefix=f".{state_path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(state, sort_keys=True))
        os.replace(tmp, state_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def start_sync_state(
    *,
    state_path: Path,
    branch: str,
    method: str,
    base_ref: str,
    lease_oid: str | None = None,
) -> None:
    state: dict[str, Any] = {"branch": branch, "method": method, "base_ref": base_ref}
    if lease_oid is not None:
        state["lease_oid"] = lease_oid
    _write_sync_state(state_path, state)


def record_conflict_state(cwd: str | Path, conflict_paths: list[str], *, state_path: Path) -> None:
    state = read_sync_state(state_path)
    state["conflict_paths"] = sorted(set(conflict_paths))
    state["allowed_staged"] = sorted(set(conflict_paths) | set(_staged_paths(cwd)))
    _write_sync_state(state_path, state)


def clear_conflict_state(*, state_path: Path) -> None:
    state = read_sync_state(state_path)
    if "conflict_paths" not in state and "allowed_staged" not in state:
        return
    state.pop("conflict_paths", None)
    state.pop("allowed_staged", None)
    if state:
        _write_sync_state(state_path, state)
    else:
        clear_sync_state(state_path)


def mark_pending_push(head: str, *, state_path: Path) -> None:
    state = read_sync_state(state_path)
    state["pending_head"] = head
    _write_sync_state(state_path, state)


def clear_sync_state(state_path: Path) -> None:
    try:
        _reject_symlinked_state_path(state_path)
        state_path.unlink(missing_ok=True)
    except OSError:
        pass


def unpushed_sync(cwd: str | Path, branch: str, base_ref: str, *, state_path: Path) -> bool:
    """A completed sync result on `branch` that `origin/<branch>` does not have yet.

    A branch with no remote ref counts: its first push may be the one that failed. A
    recorded pending push proves the local sync result was never published, even when
    another writer integrated the same base into `origin/<branch>`.
    """
    state = read_sync_state(state_path)
    pending = state.get("pending_head")
    if (
        state.get("branch") == branch
        and isinstance(pending, str)
        and pending
        and is_ancestor(cwd, pending, "HEAD")
    ):
        return True
    remote = f"refs/remotes/origin/{branch}"
    if not is_ancestor(cwd, base_ref, "HEAD"):
        return False
    return not rev_verify(cwd, remote) or not is_ancestor(cwd, base_ref, remote)


def fetch_base(cwd: str | Path, base: str, remote: str = "origin") -> bool:
    """Fetch one base branch by explicit refspec, so a bare-worktree layout (no `remote.origin.fetch`)
    still leaves `origin/<base>` current."""
    return _git(cwd, "fetch", "-q", remote, f"+refs/heads/{base}:refs/remotes/{remote}/{base}").returncode == 0


def fetch_branch(cwd: str | Path, branch: str, remote: str = "origin") -> str:
    """Fetch `branch`'s own remote ref, so a divergence check sees commits pushed since the last fetch.

    Returns "ok", "absent" when the remote has no such branch (a stale local tracking ref is ignored),
    or "error" when the fetch failed for any other reason.
    """
    ref = f"refs/heads/{branch}"
    if _git(cwd, "fetch", "-q", remote, f"+{ref}:refs/remotes/{remote}/{branch}").returncode == 0:
        return "ok"
    probe = _git(cwd, "ls-remote", "--exit-code", "--heads", remote, ref)
    return "absent" if probe.returncode == 2 else "error"


def forget_remote_branch(cwd: str | Path, branch: str, remote: str = "origin") -> None:
    """Drop a stale local tracking ref once the remote branch is confirmed gone."""
    _git(cwd, "update-ref", "-d", f"refs/remotes/{remote}/{branch}")


def unseen_remote_commits(cwd: str | Path, branch: str, remote: str = "origin") -> bool:
    """Commits on `origin/<branch>` that HEAD lacks, ignoring a rewrite of this branch's own commits.

    Patch-equivalence is what separates a rebase of work already pushed from someone else's work.
    An unreadable count counts as unseen so a rewrite never runs on unknown remote state.
    """
    remote_ref = f"refs/remotes/{remote}/{branch}"
    if not rev_verify(cwd, remote_ref):
        return False
    out = _git_out(cwd, "rev-list", "--cherry-pick", "--left-only", "--count", f"{remote}/{branch}...HEAD")
    return out != "0"


def remote_only_changed_paths(
    cwd: str | Path, branch: str, remote: str = "origin", *, ignore_cherry_picks: bool = False
) -> list[str]:
    """Paths changed by commits on `origin/<branch>` that HEAD lacks.

    With `ignore_cherry_picks`, commits patch-equivalent to HEAD's own commits are skipped,
    matching `unseen_remote_commits`.
    """
    remote_ref = f"refs/remotes/{remote}/{branch}"
    if not rev_verify(cwd, remote_ref):
        return []
    args = ["log", "--format=", "--name-only", "--no-renames"]
    if ignore_cherry_picks:
        args += ["--cherry-pick", "--left-only"]
        rev = f"{remote}/{branch}...HEAD"
    else:
        rev = f"HEAD..{remote}/{branch}"
    out = _git_out(cwd, *args, rev)
    return sorted({line for line in out.splitlines() if line})


def merge_ref(cwd: str | Path, ref: str) -> ex.CommandResult:
    return _git(cwd, "merge", "--no-edit", ref)


def rebase_ref(cwd: str | Path, ref: str) -> ex.CommandResult:
    return _git(cwd, "rebase", ref)


def abort_operation(cwd: str | Path, method: str) -> ex.CommandResult:
    return _git(cwd, "merge", "--abort") if method == "merge" else _git(cwd, "rebase", "--abort")


def finish_operation(cwd: str | Path, method: str) -> ex.CommandResult:
    if method == "merge":
        return _git(cwd, "commit", "--no-edit")
    # GIT_EDITOR overrides core.editor (agent shells commonly set GIT_EDITOR=false).
    return ex.run(
        ["git", "-c", "core.editor=true", "rebase", "--continue"],
        cwd=str(cwd),
        env={**os.environ, "GIT_EDITOR": "true"},
    )


def short_head(cwd: str | Path) -> str:
    return _git_out(cwd, "rev-parse", "--short", "HEAD")


def remote_branch_absent(cwd: str | Path, branch: str, remote: str = "origin") -> bool:
    """Whether `remote` no longer has `branch`, so a lease against its tracking ref is meaningless."""
    res = _git(cwd, "ls-remote", "--exit-code", "--heads", remote, f"refs/heads/{branch}")
    return res.returncode == 2


def remote_branch_present(cwd: str | Path, branch: str, remote: str = "origin") -> bool:
    """Whether `remote` is configured and has `branch`; a repo with no such remote has nothing to delete."""
    if _git(cwd, "remote", "get-url", remote).returncode != 0:
        return False
    return not remote_branch_absent(cwd, branch, remote)


def push_branch(
    cwd: str | Path,
    branch: str,
    method: str,
    remote: str = "origin",
    *,
    expected_oid: str | None = None,
) -> str:
    """Push `HEAD` to `branch` (never a foreign upstream); "" on success, else the failure text.

    Rebase pushes with `--force-with-lease=<branch ref>[:<expected_oid>]`; merge pushes never
    force. With `expected_oid`, the lease is checked against that OID ("" requires the branch to
    be absent) rather than a tracking ref that a fetch could have refreshed. A lease that rejects
    because the remote branch was deleted is retried once as a create.
    """
    ref = f"refs/heads/{branch}"
    owns_upstream = _git(cwd, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").returncode == 0

    def command(lease: str | None) -> list[str]:
        cmd = ["push"]
        if method == "rebase":
            suffix = f":{lease}" if lease is not None else ""
            cmd.append(f"--force-with-lease={ref}{suffix}")
        if not owns_upstream:
            cmd.append("-u")
        cmd += [remote, f"HEAD:{ref}"]
        return cmd

    res = _git(cwd, *command(expected_oid))
    if res.returncode != 0 and "stale info" in res.stderr and remote_branch_absent(cwd, branch, remote):
        forget_remote_branch(cwd, branch, remote)
        res = _git(cwd, *command(""))
    if res.returncode == 0:
        return ""
    lines = res.stderr.strip().splitlines() or ["git push failed"]
    return next((line.strip() for line in lines if "[rejected]" in line), lines[-1])


def unpushed_commits(cwd: str | Path, remote: str = "origin", ref: str = "HEAD") -> list[str] | None:
    """One-line subjects of `ref`'s commits that no ref of `remote` has; None when git can't say."""
    res = _git(cwd, "log", "--oneline", ref, "--not", f"--remotes={remote}")
    return res.stdout.splitlines() if res.returncode == 0 else None


def delete_local_branch(cwd: str | Path, branch: str) -> str:
    """Force-delete a local branch; "" on success or when it is already gone, else the failure text."""
    if not branch_exists(cwd, branch):
        return ""
    res = _git(cwd, "branch", "-D", branch)
    return "" if res.returncode == 0 else (res.stderr.strip().splitlines() or ["git branch -D failed"])[-1]


def delete_remote_branch(cwd: str | Path, branch: str, remote: str = "origin", *, only_at: str = "") -> str:
    """Delete `remote`'s copy of `branch`, only while it sits at `only_at` when given; "" on success or when it
    is already gone, else the failure text."""
    if not remote_branch_present(cwd, branch, remote):
        return ""
    lease = [f"--force-with-lease=refs/heads/{branch}:{only_at}"] if only_at else []
    res = _git(cwd, "push", *lease, remote, "--delete", branch)
    if res.returncode == 0:
        return ""
    return (res.stderr.strip().splitlines() or ["git push --delete failed"])[-1]
