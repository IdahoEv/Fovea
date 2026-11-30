"""GitHub Issues through the `gh` CLI."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.contracts import TicketFact

PROVIDER = "github"
IN_PROGRESS_LABEL = "in progress"

Runner = Callable[..., ex.CommandResult]


class TrackerError(Exception):
    pass


def fetch(repo: str, number: str, *, run: Runner = ex.run, cwd: str | None = None) -> TicketFact:
    args = ["gh", "issue", "view", number, "--json", "number,title,body,state,labels,url"]
    if repo:
        args += ["--repo", repo]
    res = run(args, cwd=cwd, timeout=60)
    if res.returncode != 0:
        raise TrackerError(f"gh issue view {number} failed: {res.stderr.strip() or res.stdout.strip()}")
    data = json.loads(res.stdout)
    labels = tuple(str(label.get("name", "")) for label in data.get("labels", []) if isinstance(label, dict))
    return TicketFact(
        provider=PROVIDER,
        id=str(data.get("number", number)),
        url=str(data.get("url", "")),
        title=str(data.get("title", "")),
        body=str(data.get("body", "")),
        state=str(data.get("state", "")).lower(),
        labels=labels,
    )


def mark_in_progress(repo: str, number: str, branch: str, *, run: Runner = ex.run, cwd: str | None = None) -> bool:
    """Comment with the branch and add the `in progress` label when the repo has one (best effort)."""
    repo_args = ["--repo", repo] if repo else []
    label = run(["gh", "issue", "edit", number, *repo_args, "--add-label", IN_PROGRESS_LABEL], cwd=cwd, timeout=60)
    comment = run(
        ["gh", "issue", "comment", number, *repo_args, "--body", f"Work started on branch `{branch}`."],
        cwd=cwd,
        timeout=60,
    )
    return label.returncode == 0 or comment.returncode == 0


def write_body(ticket: TicketFact, directory: Path) -> Path:
    path = directory / f"ticket-{ticket.id}.md"
    path.write_text(ticket.body, encoding="utf-8")
    return path
