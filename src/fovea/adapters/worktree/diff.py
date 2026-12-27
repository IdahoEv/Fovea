"""Read-only views of what the current branch changes against a base."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.adapters.worktree.git import GitError
from fovea.contracts import FileChange

# External diff and textconv drivers are commands a repository can name; a walkthrough only reads.
_DIFF = ("diff", "--no-ext-diff", "--no-textconv", "--find-renames")
_STATUSES = {"A": "added", "D": "deleted", "M": "modified", "R": "renamed", "C": "copied", "T": "modified"}


def _git(cwd: str | Path, *args: str) -> str:
    res = ex.run(["git", "--literal-pathspecs", *args], cwd=str(cwd))
    if res.returncode != 0:
        raise GitError(res.stderr.strip() or f"git {args[0]} failed")
    return res.stdout


def patch(cwd: str | Path, base: str, path: str, previous: str = "", head: str = "HEAD") -> str:
    """The unified diff of `path` since `head` left `base`."""
    paths = [p for p in (previous, path) if p]
    return _git(cwd, *_DIFF, f"{base}...{head}", "--", *paths)


def _numstat(cwd: str | Path, base: str, head: str) -> dict[str, tuple[int, int]]:
    fields = iter(_git(cwd, *_DIFF, "--numstat", "-z", f"{base}...{head}").split("\0"))
    counts: dict[str, tuple[int, int]] = {}
    for field in fields:
        if not field:
            continue
        added, deleted, path = field.split("\t", 2)
        if not path:
            # A rename leaves the path empty and follows with the old and new names.
            next(fields)
            path = next(fields)
        counts[path] = (-1 if added == "-" else int(added), -1 if deleted == "-" else int(deleted))
    return counts


def listing(cwd: str | Path, base: str, head: str = "HEAD") -> list[FileChange]:
    """Every file `head` changes since it left `base`, without patches."""
    counts = _numstat(cwd, base, head)
    fields = iter(_git(cwd, *_DIFF, "--name-status", "-z", f"{base}...{head}").split("\0"))
    out: list[FileChange] = []
    for code in fields:
        if not code:
            continue
        previous = next(fields) if code[0] in "RC" else ""
        path = next(fields)
        added, deleted = counts.get(path, (0, 0))
        out.append(FileChange(path, _STATUSES.get(code[0], "modified"), added, deleted, previous))
    return out


def changes(cwd: str | Path, base: str) -> list[FileChange]:
    """Every file HEAD changes since it left `base`, each with its patch."""
    return [replace(c, patch=patch(cwd, base, c.path, c.previous)) for c in listing(cwd, base)]


def commit_messages(cwd: str | Path, base: str) -> str:
    return _git(cwd, "log", "--no-decorate", "--format=- %s%n%w(0,2,2)%b", f"{base}..HEAD").strip()


def merge_base(cwd: str | Path, base: str, head: str = "HEAD") -> str:
    return _git(cwd, "merge-base", base, head).strip()


def file_at(cwd: str | Path, ref: str, path: str) -> str | None:
    """The file's text at `ref`, or None when it does not exist there or is not text."""
    try:
        res = ex.run(["git", "cat-file", "blob", f"{ref}:{path}"], cwd=str(cwd))
    except UnicodeDecodeError:
        return None
    return res.stdout if res.returncode == 0 else None
