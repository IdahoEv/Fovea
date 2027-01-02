"""Fovea CLI entry point.

Command modules are imported on demand: loading all of them takes longer than most commands run."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Iterable, Sequence
from importlib import import_module

Handler = Callable[[argparse.Namespace], int]

# Subcommand to its module in `fovea.commands` and the handler there, in the order the help lists them.
COMMANDS: dict[str, tuple[str, str]] = {
    "config": ("config", "handle"),
    "phase": ("phase", "handle"),
    "next": ("next_step", "handle"),
    "session": ("session", "handle"),
    "dismiss": ("session", "handle_dismiss"),
    "takeover": ("takeover", "handle"),
    "handoff": ("handoff", "handle"),
    "rename": ("describe", "handle"),
    "summary": ("describe", "handle"),
    "template": ("template", "handle"),
    "clear-alert": ("clear", "handle"),
    "clear-stale": ("clear", "handle"),
    "list": ("snapshot", "handle"),
    "show": ("snapshot", "handle"),
    "snapshot": ("snapshot", "handle"),
    "refresh": ("pr_cache", "handle"),
    "project-config": ("project_config", "handle"),
    "prompt": ("prompt", "handle"),
    "drop": ("drop", "handle"),
    "remove": ("remove", "handle"),
    "park": ("park", "handle"),
    "unpark": ("park", "handle"),
    "finish": ("finish", "handle"),
    "install": ("install", "handle_install"),
    "uninstall": ("install", "handle_uninstall"),
    "start": ("start", "handle_start"),
    "discuss": ("start", "handle_discuss"),
    "iterate": ("iterate", "handle"),
    "promote": ("promote", "handle"),
    "state-dir": ("state_dir", "handle"),
    "open-pr": ("open_pr", "handle"),
    "request-review": ("request_review", "handle"),
    "review-plan": ("review_plan", "handle"),
    "review-bots": ("review_bots", "handle"),
    "review-state": ("review_state", "handle"),
    "run-reviewer": ("review_run", "handle"),
    "merge": ("merge", "handle"),
    "worktree": ("worktree", "handle"),
    "statusline": ("statusline", "handle"),
    "sync": ("sync", "handle"),
    "tracker": ("tracker", "handle"),
    "walkthrough": ("walkthrough", "handle"),
    "repo-facts": ("repo_facts", "handle"),
    "pending-actions": ("project_review", "handle_pending"),
    "project-review-config": ("project_review", "handle_config"),
    "project-review-apply": ("project_review", "handle_apply"),
    "project-review-record": ("project_review_telemetry", "handle_record"),
    "project-review-report": ("project_review_telemetry", "handle_report"),
    "panel": ("panel", "handle"),
    "header": ("panel", "handle"),
    "jump": ("panel", "handle"),
    "footer": ("panel", "handle"),
    "resume": ("resume", "handle"),
}


def _parser_of(modules: Iterable[str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fovea",
        description="Fovea: attention-first agentic software development workflow",
    )
    subparsers = parser.add_subparsers(dest="command")
    for name in modules:
        import_module(f"fovea.commands.{name}").register_parser(subparsers)
    return parser


def build_parser() -> argparse.ArgumentParser:
    return _parser_of(dict.fromkeys(module for module, _ in COMMANDS.values()))


def _parse(arguments: list[str]) -> argparse.Namespace:
    if arguments and arguments[0] in COMMANDS:
        args, unknown = _parser_of([COMMANDS[arguments[0]][0]]).parse_known_args(arguments)
        if not unknown:
            return args
    # Only the full parser's usage line names every subcommand.
    return build_parser().parse_args(arguments)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["statusline"]:
        # Ahead of project registration too: the statusline writes only its reading.
        from fovea.commands import statusline

        return statusline.handle(_parse(arguments))
    from fovea.commands import runtime

    args = _parse(arguments)
    if not args.command:
        build_parser().print_help()
        return 0
    module, name = COMMANDS[args.command]
    handler: Handler = getattr(import_module(f"fovea.commands.{module}"), name)
    runtime.register_project_here(getattr(args, "dir", None))
    try:
        return handler(args)
    except runtime.NoMainCheckoutError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except runtime.BaseRefError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
