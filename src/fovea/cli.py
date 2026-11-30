"""Fovea CLI entry point."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from fovea.commands import config as cmd_config
from fovea.commands import phase as cmd_phase
from fovea.commands import session as cmd_session
from fovea.commands import snapshot as cmd_snapshot
from fovea.commands import takeover as cmd_takeover

Handler = Callable[[argparse.Namespace], int]

HANDLERS: dict[str, Handler] = {
    "config": cmd_config.handle,
    "phase": cmd_phase.handle,
    "session": cmd_session.handle,
    "dismiss": cmd_session.handle_dismiss,
    "takeover": cmd_takeover.handle,
    "list": cmd_snapshot.handle,
    "show": cmd_snapshot.handle,
    "snapshot": cmd_snapshot.handle,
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
    cmd_snapshot.register_parser(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    handler = HANDLERS.get(args.command or "")
    if handler is None:
        parser.print_help()
        return 0
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
