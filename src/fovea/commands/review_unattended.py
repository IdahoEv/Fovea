"""`fovea review-unattended`: the opt-in check and round counter for the unattended GitHub review loop."""

from __future__ import annotations

import argparse
from pathlib import Path

from fovea.commands import runtime
from fovea.record import paths
from fovea.record.locks import with_record_lock
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve

COUNTER_FILENAME = "review-unattended-round"


def is_active(ctx: SettingsContext) -> bool:
    return (
        resolve("reviews.github.unattended", ctx) is True
        and resolve("reviews.github.enabled", ctx) is not False
        and resolve("reviews.github.request", ctx) is not False
    )


def _counter(worktree: Path) -> Path:
    return paths.worktree_state_dir(worktree) / COUNTER_FILENAME


def _read(counter: Path) -> int:
    try:
        return int(counter.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("review-unattended", help="Unattended GitHub review: opt-in check and round counter")
    p.add_argument("action", choices=("active", "next-round", "reset"))
    p.add_argument("--max", type=int, default=None, help="With next-round: round cap (default: reviews.github.max_rounds)")
    p.add_argument("--dir", default=".", help="Working directory (default: current)")


def handle(args: argparse.Namespace) -> int:
    cwd = Path(args.dir).resolve()
    worktree = runtime.worktree_of(cwd)
    if worktree is None:
        return runtime.fail(f"{cwd} is not inside a git worktree", 2)
    ctx = runtime.settings_for(worktree)
    if args.action == "active":
        return 0 if is_active(ctx) else 1
    counter = _counter(worktree)
    if args.action == "reset":
        try:
            with with_record_lock(worktree):
                counter.unlink(missing_ok=True)
        except OSError as exc:
            return runtime.fail(f"cannot reset round counter {counter}: {exc}", 2)
        return 0
    if args.max is not None and args.max < 1:
        return runtime.fail("--max needs a positive integer", 2)
    configured = resolve("reviews.github.max_rounds", ctx, 5)
    cap = args.max if args.max is not None else int(configured)
    try:
        with with_record_lock(worktree):
            n = _read(counter) + 1
            if n > cap:
                print("cap=reached")
                return 1
            counter.parent.mkdir(parents=True, exist_ok=True)
            counter.write_text(f"{n}\n", encoding="utf-8")
    except OSError as exc:
        return runtime.fail(f"cannot write round counter {counter}: {exc}", 2)
    print(f"round={n} last=1" if n == cap else f"round={n}")
    return 0
