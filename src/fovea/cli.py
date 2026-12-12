"""Fovea CLI entry point."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from fovea.commands import clear as cmd_clear
from fovea.commands import config as cmd_config
from fovea.commands import describe as cmd_describe
from fovea.commands import install as cmd_install
from fovea.commands import open_pr as cmd_open_pr
from fovea.commands import phase as cmd_phase
from fovea.commands import pr_cache as cmd_pr_cache
from fovea.commands import prompt as cmd_prompt
from fovea.commands import runtime
from fovea.commands import session as cmd_session
from fovea.commands import snapshot as cmd_snapshot
from fovea.commands import start as cmd_start
from fovea.commands import takeover as cmd_takeover
from fovea.commands import template as cmd_template
from fovea.commands import worktree as cmd_worktree

Handler = Callable[[argparse.Namespace], int]

HANDLERS: dict[str, Handler] = {
    "config": cmd_config.handle,
    "phase": cmd_phase.handle,
    "session": cmd_session.handle,
    "dismiss": cmd_session.handle_dismiss,
    "finish": cmd_session.handle_finish,
    "takeover": cmd_takeover.handle,
    "rename": cmd_describe.handle,
    "summary": cmd_describe.handle,
    "template": cmd_template.handle,
    "clear-alert": cmd_clear.handle,
    "clear-stale": cmd_clear.handle,
    "list": cmd_snapshot.handle,
    "show": cmd_snapshot.handle,
    "snapshot": cmd_snapshot.handle,
    "refresh": cmd_pr_cache.handle,
    "prompt": cmd_prompt.handle,
    "install": cmd_install.handle_install,
    "uninstall": cmd_install.handle_uninstall,
    "start": cmd_start.handle_start,
    "discuss": cmd_start.handle_discuss,
    "open-pr": cmd_open_pr.handle,
    "worktree": cmd_worktree.handle,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fovea",
        description="Fovea: attention-first agentic software development workflow",
    )
    subparsers = parser.add_subparsers(dest="command")
    cmd_config.register_parser(subparsers)
    cmd_phase.register_parser(subparsers)
    cmd_session.register_parser(subparsers)
    cmd_takeover.register_parser(subparsers)
    cmd_describe.register_parser(subparsers)
    cmd_template.register_parser(subparsers)
    cmd_clear.register_parser(subparsers)
    cmd_snapshot.register_parser(subparsers)
    cmd_pr_cache.register_parser(subparsers)
    cmd_prompt.register_parser(subparsers)
    cmd_install.register_parser(subparsers)
    cmd_start.register_parser(subparsers)
    cmd_open_pr.register_parser(subparsers)
    cmd_worktree.register_parser(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    handler = HANDLERS.get(args.command or "")
    if handler is None:
        parser.print_help()
        return 0
    runtime.register_project_here(getattr(args, "dir", None))
    try:
        return handler(args)
    except runtime.BaseRefError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
