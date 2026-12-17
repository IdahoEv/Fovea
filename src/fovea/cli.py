"""Fovea CLI entry point.

Command modules are imported on demand: `statusline` has a latency budget the full set would spend."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

Handler = Callable[[argparse.Namespace], int]


def build_parser() -> argparse.ArgumentParser:
    from fovea.commands import (
        clear,
        config,
        describe,
        drop,
        finish,
        install,
        merge,
        open_pr,
        panel,
        phase,
        pr_cache,
        project_config,
        project_review,
        prompt,
        repo_facts,
        request_review,
        review_unattended,
        session,
        snapshot,
        start,
        state_dir,
        statusline,
        sync,
        takeover,
        template,
        tracker,
        worktree,
    )

    parser = argparse.ArgumentParser(
        prog="fovea",
        description="Fovea: attention-first agentic software development workflow",
    )
    subparsers = parser.add_subparsers(dest="command")
    for module in (
        config, phase, session, takeover, describe, template, clear, snapshot, pr_cache, project_config, prompt,
        drop, finish, install, start, state_dir, open_pr, request_review, review_unattended, merge, worktree,
        statusline, sync, tracker, repo_facts, project_review, panel,
    ):
        module.register_parser(subparsers)
    return parser


def handlers() -> dict[str, Handler]:
    from fovea.commands import (
        clear,
        config,
        describe,
        drop,
        finish,
        install,
        merge,
        open_pr,
        panel,
        phase,
        pr_cache,
        project_config,
        project_review,
        prompt,
        repo_facts,
        request_review,
        review_unattended,
        session,
        snapshot,
        start,
        state_dir,
        statusline,
        sync,
        takeover,
        template,
        tracker,
        worktree,
    )

    return {
        "config": config.handle,
        "phase": phase.handle,
        "session": session.handle,
        "dismiss": session.handle_dismiss,
        "finish": finish.handle,
        "takeover": takeover.handle,
        "rename": describe.handle,
        "summary": describe.handle,
        "template": template.handle,
        "clear-alert": clear.handle,
        "clear-stale": clear.handle,
        "list": snapshot.handle,
        "show": snapshot.handle,
        "snapshot": snapshot.handle,
        "panel": panel.handle,
        "jump": panel.handle,
        "footer": panel.handle,
        "refresh": pr_cache.handle,
        "prompt": prompt.handle,
        "install": install.handle_install,
        "uninstall": install.handle_uninstall,
        "start": start.handle_start,
        "discuss": start.handle_discuss,
        "state-dir": state_dir.handle,
        "open-pr": open_pr.handle,
        "request-review": request_review.handle,
        "review-unattended": review_unattended.handle,
        "project-config": project_config.handle,
        "merge": merge.handle,
        "sync": sync.handle,
        "drop": drop.handle,
        "worktree": worktree.handle,
        "statusline": statusline.handle,
        "tracker": tracker.handle,
        "repo-facts": repo_facts.handle,
        "pending-actions": project_review.handle_pending,
        "project-review-config": project_review.handle_config,
        "project-review-apply": project_review.handle_apply,
    }


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments == ["statusline"]:
        # Ahead of project registration too: the statusline writes only its reading.
        from fovea.commands import statusline

        return statusline.run()
    from fovea.commands import runtime

    parser = build_parser()
    args = parser.parse_args(arguments)
    handler = handlers().get(args.command or "")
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
