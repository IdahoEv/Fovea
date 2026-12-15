"""`fovea tracker`: list and create tickets through the configured tracker provider."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fovea.adapters.tracker import TrackerError, Unsupported, for_provider
from fovea.commands import runtime
from fovea.settings.resolve import resolve

DEFAULT_LIMIT = 500


class Tracker:
    """The provider for one repository: `--provider`, else the `tracker.provider` setting."""

    def __init__(self, directory: Path, provider: str = "") -> None:
        self.cwd = str(directory)
        self.provider = provider or str(resolve("tracker.provider", runtime.settings_for(directory), "github"))

    def list_issues(self, state: str, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
        page: dict[str, Any] = for_provider(self.provider).list_issues(state, limit, cwd=self.cwd)
        return page

    def create_issue(self, title: str, body: str, labels: Sequence[str] = ()) -> dict[str, Any]:
        made: dict[str, Any] = for_provider(self.provider).create_issue(title, body, labels, cwd=self.cwd)
        return made


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("tracker", help="List and create tickets (exit 2: the provider cannot)")
    sub = p.add_subparsers(dest="tracker_cmd", required=True)
    lst = sub.add_parser("list", help='Print {"truncated", "issues"} as JSON')
    lst.add_argument("--state", choices=("open", "closed", "all"), default="open")
    lst.add_argument("--limit", type=_positive, default=DEFAULT_LIMIT)
    create = sub.add_parser("create", help='File a ticket and print {"id", "url"}')
    create.add_argument("--title", required=True)
    create.add_argument("--body-file", required=True)
    create.add_argument("--label", action="append", default=[])
    for command in (lst, create):
        command.add_argument("--provider", default="")
        command.add_argument("--dir", default=".")


def handle(args: argparse.Namespace) -> int:
    try:
        tracker = Tracker(Path(args.dir).resolve(), args.provider)
        if args.tracker_cmd == "list":
            result = tracker.list_issues(args.state, args.limit)
        else:
            body = Path(args.body_file).read_text(encoding="utf-8")
            result = tracker.create_issue(args.title, body, args.label)
    except Unsupported as exc:
        return runtime.fail(str(exc), 2)
    except (TrackerError, OSError) as exc:
        return runtime.fail(str(exc))
    print(json.dumps(result, ensure_ascii=False))
    return 0
