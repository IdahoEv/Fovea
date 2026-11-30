"""Fovea CLI entry point."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from fovea.commands import config as cmd_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fovea",
        description="Fovea: attention-first agentic software development workflow",
    )
    subparsers = parser.add_subparsers(dest="command")
    cmd_config.register_parser(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "config":
        return cmd_config.handle(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
