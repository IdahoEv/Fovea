"""Read-only views of one pull request through `gh`: its description, files and file contents."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from fovea.adapters import exec as ex
from fovea.adapters.forge.github import ForgeError, Runner
from fovea.contracts import FileChange

_FIELDS = "number,title,body,baseRefName,headRefName,baseRefOid,headRefOid,url,closingIssuesReferences"
_TIMEOUT = 60
_STATUSES = {"removed": "deleted"}


@dataclass(frozen=True)
class PrView:
    number: int
    title: str
    body: str
    base: str
    head: str
    base_oid: str
    head_oid: str
    url: str
    closing: tuple[str, ...] = ()


def _gh(args: list[str], *, run: Runner, cwd: str | None) -> str:
    res = run(["gh", *args], cwd=cwd, timeout=_TIMEOUT)
    if res.returncode != 0:
        raise ForgeError(f"gh {' '.join(args[:2])} failed: {res.stderr.strip() or res.stdout.strip()}")
    return res.stdout


def _parse(text: str, what: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ForgeError(f"{what} printed no JSON: {exc}") from exc


def view(repo: str, number: str = "", *, run: Runner = ex.run, cwd: str | None = None) -> PrView:
    """PR `number` of `repo`, or the current branch's PR when no number is given."""
    # `gh pr view --repo` needs an explicit PR, so the branch's own PR is looked up without it.
    target = [number, *(["--repo", repo] if repo else [])] if number else []
    data = _parse(_gh(["pr", "view", *target, "--json", _FIELDS], run=run, cwd=cwd), "gh pr view")
    closing = data.get("closingIssuesReferences") or []
    return PrView(
        number=int(data["number"]),
        title=str(data.get("title", "")),
        body=str(data.get("body", "") or ""),
        base=str(data.get("baseRefName", "")),
        head=str(data.get("headRefName", "")),
        base_oid=str(data.get("baseRefOid", "")),
        head_oid=str(data.get("headRefOid", "")),
        url=str(data.get("url", "")),
        closing=tuple(str(i["url"]) for i in closing if isinstance(i, dict) and i.get("url")),
    )


def files(repo: str, number: int, *, run: Runner = ex.run, cwd: str | None = None) -> list[FileChange]:
    """Every changed file; GitHub omits `patch` for large and binary files."""
    out = _gh(["api", f"repos/{repo}/pulls/{number}/files", "--paginate", "--slurp"], run=run, cwd=cwd)
    return [
        FileChange(
            path=str(item["filename"]),
            status=_STATUSES.get(str(item.get("status", "")), str(item.get("status", ""))),
            additions=int(item.get("additions", 0)),
            deletions=int(item.get("deletions", 0)),
            previous=str(item.get("previous_filename", "")),
            patch=str(item.get("patch", "")),
        )
        for page in _parse(out, "gh api pulls/files")
        for item in page
    ]


def merge_base(repo: str, base: str, head: str, *, run: Runner = ex.run, cwd: str | None = None) -> str:
    """The commit a PR's diff starts from, which is behind `base` once the base branch moves on."""
    url = f"repos/{repo}/compare/{base}...{head}"
    sha = _gh(["api", url, "--jq", ".merge_base_commit.sha"], run=run, cwd=cwd).strip()
    if not sha:
        raise ForgeError(f"GitHub names no merge base for {base}...{head}")
    return sha


def contents(repo: str, path: str, ref: str, *, run: Runner = ex.run, cwd: str | None = None) -> str | None:
    """The file at `ref`, or None when it does not exist there or is not text."""
    url = f"repos/{repo}/contents/{quote(path)}?ref={quote(ref)}"
    try:
        res = run(["gh", "api", "-H", "Accept: application/vnd.github.raw", url], cwd=cwd, timeout=_TIMEOUT)
    except UnicodeDecodeError:
        return None
    if res.returncode == 0:
        return res.stdout
    if "HTTP 404" in res.stderr:
        return None
    raise ForgeError(f"gh api contents of {path} failed: {res.stderr.strip()}")


def current_number(*, run: Runner = ex.run, cwd: str | None = None) -> str:
    """The current branch's PR number; raises `ForgeError` when it has none."""
    return str(_parse(_gh(["pr", "view", "--json", "number"], run=run, cwd=cwd), "gh pr view")["number"])


def owner_and_name(*, run: Runner = ex.run, cwd: str | None = None) -> tuple[str, str]:
    data = _parse(_gh(["repo", "view", "--json", "owner,name"], run=run, cwd=cwd), "gh repo view")
    return str(data["owner"]["login"]), str(data["name"])


def reviews(owner: str, name: str, number: str, *, run: Runner = ex.run, cwd: str | None = None) -> list[dict[str, Any]]:
    url = f"repos/{owner}/{name}/pulls/{number}/reviews"
    out = _gh(["api", url, "--paginate", "--slurp"], run=run, cwd=cwd)
    return [item for page in _parse(out, "gh api pulls/reviews") for item in page]


def issue_comments(
    owner: str, name: str, number: str, *, run: Runner = ex.run, cwd: str | None = None
) -> list[dict[str, Any]]:
    url = f"repos/{owner}/{name}/issues/{number}/comments"
    out = _gh(["api", url, "--paginate", "--slurp"], run=run, cwd=cwd)
    return [item for page in _parse(out, "gh api issues/comments") for item in page]


REVIEW_REQUESTS_QUERY = """
query($o: String!, $r: String!, $n: Int!, $before: String) {
  repository(owner: $o, name: $r) { pullRequest(number: $n) {
    timelineItems(last: 30, before: $before, itemTypes: [REVIEW_REQUESTED_EVENT, REVIEW_REQUEST_REMOVED_EVENT]) {
      pageInfo { hasPreviousPage startCursor }
      nodes { __typename
        ... on ReviewRequestedEvent { createdAt requestedReviewer { ... on Bot { login } } }
        ... on ReviewRequestRemovedEvent { createdAt requestedReviewer { ... on Bot { login } } } } } } } }
"""


def review_request_events(
    owner: str, name: str, number: str, *, run: Runner = ex.run, cwd: str | None = None
) -> list[dict[str, Any]]:
    """Review requests and removals in chronological order; requests to bots appear only in the timeline."""
    pages: list[list[dict[str, Any]]] = []
    before: str | None = None
    while True:
        args = ["api", "graphql", "-f", f"query={REVIEW_REQUESTS_QUERY}", "-f", f"o={owner}", "-f", f"r={name}"]
        args.extend(["-F", f"n={number}"])
        if before:
            args.extend(["-f", f"before={before}"])
        data = _parse(_gh(args, run=run, cwd=cwd), "gh api graphql")
        conn = data["data"]["repository"]["pullRequest"]["timelineItems"]
        pages.append(list(conn["nodes"]))
        info = conn.get("pageInfo") or {}
        cursor = info.get("startCursor")
        if not info.get("hasPreviousPage") or not cursor:
            break
        before = str(cursor)
    return [event for page in reversed(pages) for event in page]


def head_committed_at(number: str, *, run: Runner = ex.run, cwd: str | None = None) -> str:
    data = _parse(_gh(["pr", "view", number, "--json", "commits"], run=run, cwd=cwd), "gh pr view")
    commits = data["commits"]
    return str(commits[-1]["committedDate"]) if commits else ""
