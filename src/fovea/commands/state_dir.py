"""`fovea state-dir`: print the per-worktree state directory under the Fovea state root."""

from __future__ import annotations

import argparse
from pathlib import Path

from fovea.commands import runtime
from fovea.record import paths


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("state-dir", help="Print the per-worktree state directory")
    p.add_argument("--dir", default=".", help="Path inside the worktree (default: current)")


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    worktree = runtime.worktree_of(directory)
    if worktree is None:
        return runtime.fail(f"{directory} is not inside a git worktree")
    print(paths.worktree_state_dir(worktree))
    return 0
