"""`fovea worktree hook create|remove`: Claude Code's worktree hooks.

A registered hook replaces Claude's own git behaviour in every repository and cannot decline,
so repositories Fovea doesn't use get that behaviour reproduced here.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

from fovea.adapters.worktree import git
from fovea.commands import runtime, worktree_place

Create = Callable[[Path, str], tuple[Path, list[str]]]
Remove = Callable[[Path, Path], int]


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("hook", help="Claude Code's worktree hooks; reads the hook payload on stdin")
    p.add_argument("event", choices=("create", "remove"))


def handle(args: argparse.Namespace, *, create: Create, remove: Remove) -> int:
    payload = json.loads(sys.stdin.read() or "{}")
    cwd = Path(str(payload.get("cwd") or "."))
    if args.event == "create":
        return _create(cwd, str(payload.get("name") or ""), create)
    return _remove(Path(str(payload.get("worktree_path") or "")), remove)


def _create(cwd: Path, name: str, create: Create) -> int:
    if not name:
        return runtime.fail("WorktreeCreate payload has no name")
    try:
        main = Path(git.main_worktree(cwd))
    except git.NoMainCheckoutError:
        if not git.toplevel(cwd):
            raise
        main = Path(git.toplevel(cwd))
    if worktree_place.fovea_used(main):
        target, seeded = create(main, name)
        if target == main:
            return runtime.fail(f"branch {name} is checked out in the main checkout {main}")
    else:
        target, seeded = _claude_default(main, name)
    for line in seeded:
        print(line, file=sys.stderr)
    print(target)
    return 0


def _claude_default(main: Path, name: str) -> tuple[Path, list[str]]:
    slug = name.replace("/", "+")
    target = main / ".claude" / "worktrees" / slug
    if any(Path(w.path) == target.resolve() for w in git.list_worktrees(main, git_dirs=False)):
        return target, []
    git.fetch(main)
    try:
        start = git.base_ref(main)
    except git.BaseRefError:
        start = "HEAD"
    git.add_worktree(main, target, f"worktree-{slug}", start)
    return target, _copy_included(main, target)


def _copy_included(main: Path, target: Path) -> list[str]:
    done: list[str] = []
    for rel in git.worktree_includes(main):
        if rel.startswith(".claude/worktrees/") or (target / rel).exists():
            continue
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(main / rel, target / rel, follow_symlinks=False)
        done.append(f"copy: {rel}")
    return done


def _remove(path: Path, remove: Remove) -> int:
    if not path.is_dir():
        return 0
    worktrees = git.list_worktrees(path, git_dirs=False)
    main = Path(next((w for w in worktrees if w.is_main), worktrees[0]).path)
    branch = git.current_branch(path)
    code = remove(main, path.resolve())
    if code == 0 and branch:
        git.delete_merged_branch(main, branch)
    return code
