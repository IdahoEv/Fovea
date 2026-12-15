"""`fovea repo-facts`: the default branch and repository metadata."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from fovea.adapters.worktree import git
from fovea.commands import runtime


def default_branch(directory: Path) -> str:
    """Asks the remote before guessing `main`/`master` from local refs; empty when the guess names no commit."""
    resolved = git.origin_head_branch(directory) or git.remote_default_branch(directory)
    if resolved:
        return resolved
    try:
        git.base_ref(directory)
    except git.BaseRefError:
        return ""
    return git.default_branch(directory)


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("repo-facts", help="Print repository facts as JSON")
    p.add_argument("fact", nargs="?", choices=("default-branch",), help="Print one fact as plain text")
    p.add_argument("--dir", default=".")


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    facts = git.repo_facts(directory)
    if facts is None:
        return runtime.fail("not inside a git repo")
    branch = default_branch(directory)
    if not branch:
        return runtime.fail("cannot resolve the default branch")
    if args.fact:
        print(branch)
    else:
        print(json.dumps(asdict(facts) | {"default_branch": branch}, ensure_ascii=False))
    return 0
