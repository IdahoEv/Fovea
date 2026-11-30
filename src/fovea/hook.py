"""Agent hook entry point (fovea-hook)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fovea-hook",
        description="Fovea agent hook dispatcher",
    )
    parser.add_argument(
        "event",
        nargs="?",
        default="",
        help="Hook event name (e.g. session-start, session-end, permission-request, notification, user-prompt-submit, stop)",
    )
    parser.add_argument(
        "--tool",
        default="claude",
        help="Agent tool name (default: claude)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.event:
        parser.print_help()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
