"""`fovea worktree` (`wm`): create, list, locate, and remove sibling worktrees, seeding synced paths."""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.commands import prune, runtime
from fovea.record import paths
from fovea.settings.resolve import resolve_all


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("worktree", help="Manage this repository's worktrees (also `wm`)")
    sub = p.add_subparsers(dest="worktree_cmd", required=True)
    add = sub.add_parser("add", help="Create a worktree and branch beside the main checkout")
    add.add_argument("branch")
    add.add_argument("--name", default="", help="Directory name (default: the branch name)")
    add.add_argument("--base", default="", help="Start point (default: origin/<default branch>)")
    add.add_argument("--dir", default=".")
    lst = sub.add_parser("list", help="List worktrees")
    lst.add_argument("--dir", default=".")
    path = sub.add_parser("path", help="Print the path of the worktree holding a branch")
    path.add_argument("branch")
    path.add_argument("--dir", default=".")
    rm = sub.add_parser("remove", help="Remove a worktree (refuses dirty trees unless --force)")
    rm.add_argument("target", help="Branch name or worktree path")
    rm.add_argument("--force", action="store_true")
    rm.add_argument("--dir", default=".")
    prune.register(sub)


def sync_rules(main: Path) -> dict[str, Any]:
    values = resolve_all(runtime.settings_for(main))
    return {k.removeprefix("worktree.sync."): v for k, v in values.items() if k.startswith("worktree.sync.")}


def seed(main: Path, worktree: Path, rules: dict[str, Any]) -> list[str]:
    """Link or copy each `worktree.sync` path that exists in the main checkout and not in the new tree."""
    done: list[str] = []
    main_resolved = main.resolve()
    for pattern, rule in rules.items():
        mode = rule if isinstance(rule, str) else ("copy" if isinstance(rule, dict) and rule.get("copy") else "link")
        if mode == "off":
            continue
        excludes = list(rule.get("exclude", [])) if isinstance(rule, dict) else []
        bare = pattern.rstrip("/")
        if not bare or Path(bare).is_absolute() or ".." in Path(bare).parts or ".git" in Path(bare).parts:
            continue
        matches = sorted(main.glob(bare)) if any(c in bare for c in "*?[") else [main / bare]
        for source in matches:
            if not source.exists():
                continue
            try:
                rel = source.relative_to(main)
            except ValueError:
                continue
            if ".." in rel.parts or ".git" in rel.parts or not source.parent.resolve().is_relative_to(main_resolved):
                continue
            target = worktree / rel
            if target.exists() or target.is_symlink():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if mode == "copy":
                if source.is_dir():
                    shutil.copytree(source, target, ignore=shutil.ignore_patterns(*excludes))
                else:
                    shutil.copy2(source, target)
            else:
                os.symlink(source, target)
            done.append(f"{mode}: {source.relative_to(main)}")
    return done


def create(directory: Path, branch: str, *, name: str = "", base: str = "") -> tuple[Path, list[str]]:
    main_str = git.main_worktree(directory)
    if not main_str:
        raise git.GitError(f"{directory} is not inside a git repository")
    main = Path(main_str)
    existing = next((w for w in git.list_worktrees(main) if w.branch == branch), None)
    if existing is not None:
        return Path(existing.path), []
    git.fetch(main)
    start_point = base or git.base_ref(main)
    # Settings read the base ref too; resolve them first so a failure can't strand a new worktree.
    rules = sync_rules(main)
    target = main.parent / (name or branch.replace("/", "-"))
    git.add_worktree(main, target, branch, start_point)
    paths.clear_worktree_state(target)
    return target, seed(main, target, rules)


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    try:
        if args.worktree_cmd == "prune":
            return prune.handle(args)
        if args.worktree_cmd == "add":
            path, seeded = create(directory, args.branch, name=args.name, base=args.base)
            for line in seeded:
                print(line)
            print(path)
            return 0
        if args.worktree_cmd == "list":
            for wt in git.list_worktrees(directory):
                print(f"{wt.path}\t{wt.branch or '(detached)'}{'\t(main)' if wt.is_main else ''}")
            return 0
        if args.worktree_cmd == "path":
            found = next((w for w in git.list_worktrees(directory) if w.branch == args.branch), None)
            if found is None:
                return runtime.fail(f"no worktree holds branch {args.branch}")
            print(found.path)
            return 0
        target = next((w for w in git.list_worktrees(directory) if args.target in (w.branch, w.path)), None)
        if target is None:
            return runtime.fail(f"no worktree for {args.target}")
        if target.is_main:
            return runtime.fail("refusing to remove the main checkout")
        git.remove_worktree(directory, target.path, force=args.force)
        paths.clear_worktree_state(target.path)
        print(f"removed: {target.path}")
        return 0
    except git.GitError as exc:
        return runtime.fail(str(exc))
