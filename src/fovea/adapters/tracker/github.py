"""GitHub Issues through the `gh` CLI."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex
from fovea.adapters.tracker import LabelRejected, TrackerError
from fovea.contracts import TicketFact

PROVIDER = "github"
IN_PROGRESS_LABEL = "in progress"

Runner = Callable[..., ex.CommandResult]


def fetch(repo: str, number: str, *, run: Runner = ex.run, cwd: str | None = None) -> TicketFact:
    args = ["gh", "issue", "view", number, "--json", "number,title,body,state,labels,url"]
    if repo:
        args += ["--repo", repo]
    try:
        res = run(args, cwd=cwd, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TrackerError(f"gh issue view {number} failed: {exc}") from exc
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


def mark_in_progress(
    repo: str, number: str, branch: str, *, state: str = "", run: Runner = ex.run, cwd: str | None = None
) -> None:
    """Comment with the branch and add the `in progress` label when the repo has one; either one is enough."""
    repo_args = ["--repo", repo] if repo else []
    failures: list[str] = []
    for args in (
        ["issue", "edit", number, *repo_args, "--add-label", IN_PROGRESS_LABEL],
        ["issue", "comment", number, *repo_args, "--body", f"Work started on branch `{branch}`."],
    ):
        try:
            _gh(args, run=run, cwd=cwd)
        except TrackerError as exc:
            failures.append(str(exc))
    if len(failures) == 2:
        raise TrackerError("; ".join(failures))


def describe_refs(ids: Sequence[str]) -> str:
    noun = "issues" if len(ids) > 1 else "issue"
    return f"GitHub {noun} {', '.join('#' + i for i in ids)}"


def close_issue(repo: str, number: str, comment: str, *, run: Runner = ex.run, cwd: str | None = None) -> None:
    repo_args = ["--repo", repo] if repo else []
    _gh(["issue", "close", number, *repo_args, "--comment", comment], run=run, cwd=cwd)


def write_body(ticket: TicketFact, directory: Path) -> Path:
    path = directory / f"ticket-{ticket.id}.md"
    path.write_text(ticket.body, encoding="utf-8")
    return path


def _gh(args: list[str], *, run: Runner, cwd: str | None, input_text: str | None = None) -> str:
    try:
        res = run(["gh", *args], cwd=cwd, input_text=input_text, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TrackerError(f"gh {' '.join(args[:2])} failed: {exc}") from exc
    if res.returncode != 0:
        raise TrackerError(f"gh {' '.join(args[:2])} failed: {res.stderr.strip() or res.stdout.strip()}")
    return res.stdout


def list_issues(state: str, limit: int, *, run: Runner = ex.run, cwd: str | None = None) -> dict[str, Any]:
    """`truncated` means more than `limit` matched; one extra is asked for to tell that from a full page."""
    out = _gh(
        ["issue", "list", "--state", state, "--limit", str(limit + 1),
         "--json", "number,title,state,labels,url,updatedAt,body"],
        run=run, cwd=cwd,
    )
    try:
        issues = [
            {"id": i["number"], "title": i["title"], "state": i["state"],
             "labels": [label["name"] for label in i["labels"]], "url": i["url"],
             "updated": i["updatedAt"], "body": i["body"]}
            for i in json.loads(out)
        ]
    except (ValueError, KeyError, TypeError) as exc:
        raise TrackerError(f"gh issue list returned malformed output: {exc}") from exc
    return {"truncated": len(issues) > limit, "issues": issues[:limit]}


def create_issue(
    title: str, body: str, labels: Sequence[str] = (), *, run: Runner = ex.run, cwd: str | None = None
) -> dict[str, Any]:
    args = ["issue", "create", "--title", title, "--body-file", "-"]
    for label in labels:
        args += ["--label", label]
    try:
        out = _gh(args, run=run, cwd=cwd, input_text=body)
    except TrackerError as exc:
        # A timeout may follow a successful create, so only gh's own label complaint counts as a rejection.
        if labels and exc.__cause__ is None and "label" in str(exc).lower():
            raise LabelRejected(str(exc)) from exc
        raise
    lines = out.strip().splitlines()
    url = lines[-1] if lines else ""
    number = url.rsplit("/", 1)[-1]
    if not number.isdigit():
        raise TrackerError(f"gh issue create returned no issue URL: {url!r}")
    return {"id": int(number), "url": url}
