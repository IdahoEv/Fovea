"""`fovea worktree hook create|remove`: Claude Code's worktree hooks.

A registered hook replaces Claude's own git behaviour in every repository and cannot decline,
so repositories Fovea doesn't use get that behaviour reproduced here.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

from fovea.adapters.worktree import git
from fovea.commands import runtime, worktree_place
from fovea.lifecycle import session as session_lc

Create = Callable[[Path, str], tuple[Path, list[str]]]
Remove = Callable[[Path, Path, str], int]


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("hook", help="Claude Code's worktree hooks; reads the hook payload on stdin")
    p.add_argument("event", choices=("create", "remove"))


def handle(args: argparse.Namespace, *, create: Create, remove: Remove) -> int:
    payload = json.loads(sys.stdin.read() or "{}")
    cwd = Path(str(payload.get("cwd") or "."))
    if args.event == "create":
        return _create(cwd, str(payload.get("name") or ""), create)
    native = str(payload.get("session_id") or "")
    caller = session_lc.session_id_of("claude", native) if native else ""
    return _remove(Path(str(payload.get("worktree_path") or "")), caller, remove)


def _create(cwd: Path, name: str, create: Create) -> int:
    if not name:
        return runtime.fail("WorktreeCreate payload has no name")
    main, can_lay_out = _main_checkout(cwd)
    if can_lay_out and worktree_place.fovea_used(main):
        taken = _taken_by(main, name)
        if taken:
            return runtime.fail(f"branch {name} is already checked out at {taken}; choose another name")
        new = not git.branch_exists(main, name)
        target, seeded = create(main, name)
        if new:
            git.mark_hook_branch(main, name)
    else:
        target, seeded = _claude_default(main, name, cwd)
    for line in seeded:
        print(line, file=sys.stderr)
    print(target)
    return 0


def _main_checkout(cwd: Path) -> tuple[Path, bool]:
    """The checkout to place the worktree from, and whether the sibling layout fits it."""
    top = git.toplevel(cwd)
    try:
        main = Path(git.main_worktree(cwd))
    except git.NoMainCheckoutError:
        if not top:
            raise
        return Path(top), True
    # A submodule's main entry is its git dir, which must not gain worktrees.
    anchor = git.toplevel(main)
    return (main, True) if anchor and Path(anchor).resolve() == main.resolve() else (Path(top), False)


def _taken_by(main: Path, branch: str) -> str:
    """A checkout holding `branch` that this hook must not hand to Claude, which may later remove it."""
    held = next((w for w in git.list_worktrees(main, git_dirs=False) if w.branch == branch), None)
    if held is None:
        return ""
    ours = main.parent / worktree_place.directory_name(main, branch)
    path = Path(held.path)
    reusable = not held.is_main and path.resolve() == ours.resolve() and path.is_dir()
    return "" if reusable else held.path


def _claude_default(main: Path, name: str, cwd: Path) -> tuple[Path, list[str]]:
    slug = name.replace("/", "+")
    target = main / ".claude" / "worktrees" / slug
    listed = git.list_worktrees(main, git_dirs=False)
    if target.is_dir() and any(Path(w.path) == target.resolve() for w in listed):
        return target, []
    git.fetch(main)
    branch = f"worktree-{slug}"
    new = not git.branch_exists(main, branch)
    git.add_worktree(main, target, branch, _default_start(main, cwd))
    if new:
        git.mark_hook_branch(main, branch)
    return target, worktree_place.copy_included(main, target)


def _default_start(main: Path, cwd: Path) -> str:
    """Claude's choice: the remote default branch, else the session's current HEAD."""
    try:
        base = git.base_ref(main)
    except git.BaseRefError:
        base = ""
    return base if base.startswith("origin/") else git.head_sha(cwd)


def _seeded_links(main: Path, path: Path) -> list[str]:
    """Untracked links into the main checkout. An ignore pattern like `.claude/` misses a link, so git
    counts our own seeding as dirt. Empty when anything else has changed."""
    changed = git.changed_paths(path) or []
    links = [rel for rel in changed if (path / rel).is_symlink() and (path / rel).readlink() == main / rel]
    return links if len(links) == len(changed) else []


def _remove(path: Path, caller: str, remove: Remove) -> int:
    if not path.is_dir():
        return 0
    worktrees = git.list_worktrees(path, git_dirs=False)
    main = Path(next((w for w in worktrees if w.is_main), worktrees[0]).path)
    branch = git.current_branch(path)
    links = _seeded_links(main, path)
    for rel in links:
        (path / rel).unlink()
    try:
        code = remove(main, path.resolve(), caller)
    finally:
        if path.is_dir():
            for rel in links:
                os.symlink(main / rel, path / rel)
    if code == 0 and branch:
        git.delete_hook_branch(main, branch)
    return code
