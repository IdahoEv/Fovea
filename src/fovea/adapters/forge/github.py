"""GitHub pull requests through the `gh` CLI."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.contracts import PrFacts, PrStatus

Runner = Callable[..., ex.CommandResult]
FIELDS = "number,state,url,title,headRefOid,mergedAt,baseRefName"


class ForgeError(Exception):
    pass


class RateLimited(ForgeError):
    pass


STATUS_FIELDS = (
    "number,state,headRefOid,mergedAt,isDraft,url,mergeable,reviewDecision,latestReviews,statusCheckRollup"
)
STATUS_TIMEOUT = 20
RATE_LIMIT_RE = re.compile(r"rate limit|HTTP 429", re.IGNORECASE)
FAILED_CONCLUSIONS = {"FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "STALE"}
FAILED_STATES = {"FAILURE", "ERROR"}
PENDING_STATES = {"PENDING", "EXPECTED"}
PASSING_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
PASSING_STATES = {"SUCCESS"}
DECISIONS = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested", "REVIEW_REQUIRED": "review_required"}


def _facts(data: dict[str, object]) -> PrFacts:
    state = str(data.get("state", "")).lower()
    return PrFacts(
        number=int(str(data.get("number", 0))),
        state={"open": "open", "merged": "merged", "closed": "closed"}.get(state, state),
        url=str(data.get("url", "")),
        title=str(data.get("title", "")),
        head=str(data.get("headRefOid", "") or ""),
        head_source="remote",
        merged_at=str(data.get("mergedAt", "") or ""),
        base=str(data.get("baseRefName", "") or ""),
    )


def _repo_args(repo: str) -> list[str]:
    return ["--repo", repo] if repo else []


def find_pr(repo: str, branch: str, *, run: Runner = ex.run, cwd: str | None = None) -> PrFacts | None:
    res = run(
        ["gh", "pr", "list", *_repo_args(repo), "--head", branch, "--state", "all", "--json", FIELDS],
        cwd=cwd,
        timeout=60,
    )
    if res.returncode != 0:
        raise ForgeError(f"gh pr list failed: {res.stderr.strip()}")
    items = [i for i in json.loads(res.stdout or "[]") if isinstance(i, dict)]
    open_items = [i for i in items if str(i.get("state", "")).lower() == "open"]
    chosen = (open_items or items)[:1]
    return _facts(chosen[0]) if chosen else None


def open_pr_base(repo: str, branch: str, *, run: Runner = ex.run, cwd: str | None = None) -> str:
    """The open PR's base branch for `branch`, or "" when there is none or `gh` cannot say."""
    try:
        facts = find_pr(repo, branch, run=run, cwd=cwd)
    except (ForgeError, OSError, subprocess.SubprocessError, TypeError, ValueError):
        return ""
    return facts.base if facts is not None and facts.state == "open" else ""


def default_branch(repo: str, *, run: Runner = ex.run, cwd: str | None = None) -> str:
    """The repository's default branch per `gh`, or "" when `gh` cannot say."""
    try:
        res = run(
            ["gh", "repo", "view", *([repo] if repo else []), "--json", "defaultBranchRef",
             "-q", ".defaultBranchRef.name"],
            cwd=cwd,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


def _checks(rollup: object) -> str:
    items = [i for i in rollup if isinstance(i, dict)] if isinstance(rollup, list) else []
    if not items:
        return "none"
    failing = pending = unknown = False
    for item in items:
        if item.get("__typename") == "StatusContext":
            state = str(item.get("state", "")).upper()
            failing |= state in FAILED_STATES
            pending |= state in PENDING_STATES
            unknown |= state not in FAILED_STATES | PENDING_STATES | PASSING_STATES
        else:
            conclusion = str(item.get("conclusion", "") or "").upper()
            completed = str(item.get("status", "")).upper() == "COMPLETED"
            failing |= conclusion in FAILED_CONCLUSIONS
            pending |= not completed
            unknown |= completed and conclusion not in FAILED_CONCLUSIONS | PASSING_CONCLUSIONS
    return "failing" if failing else "pending" if pending else "unknown" if unknown else "passing"


def _approval(decision: object, latest_reviews: object) -> str:
    """With no review rule on the branch GitHub reports no decision, so fall back to the latest reviews."""
    if str(decision or "") in DECISIONS:
        return DECISIONS[str(decision)]
    states = {str(r.get("state", "")) for r in latest_reviews if isinstance(r, dict)} if isinstance(
        latest_reviews, list
    ) else set()
    if "CHANGES_REQUESTED" in states:
        return "changes_requested"
    return "approved" if "APPROVED" in states else "none"


def pr_status(repo: str, number: int, *, run: Runner = ex.run, cwd: str | None = None) -> PrStatus:
    argv = ["gh", "pr", "view", str(number), *_repo_args(repo), "--json", STATUS_FIELDS]
    try:
        res = run(argv, cwd=cwd, timeout=STATUS_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ForgeError(f"gh pr view failed: {exc}") from exc
    if res.returncode != 0:
        message = res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
        raise (RateLimited if RATE_LIMIT_RE.search(message) else ForgeError)(f"gh pr view failed: {message}")
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise ForgeError(f"gh pr view returned unreadable output: {exc}") from exc
    if not isinstance(data, dict):
        raise ForgeError("gh pr view returned unreadable output")
    facts = _facts(data)
    return PrStatus(
        number=facts.number,
        state=facts.state,
        head=facts.head,
        checks=_checks(data.get("statusCheckRollup")),
        approval=_approval(data.get("reviewDecision"), data.get("latestReviews")),
        conflicts={"MERGEABLE": "clean", "CONFLICTING": "conflicting"}.get(str(data.get("mergeable", "")), "unknown"),
        draft=bool(data.get("isDraft")),
        merged_at=facts.merged_at,
        url=facts.url,
    )


def create_pr(
    repo: str,
    *,
    branch: str,
    base: str,
    title: str,
    body_file: Path,
    draft: bool = False,
    run: Runner = ex.run,
    cwd: str | None = None,
) -> PrFacts:
    args = ["gh", "pr", "create", *_repo_args(repo), "--head", branch, "--base", base, "--title", title,
            "--body-file", str(body_file)]
    if draft:
        args.append("--draft")
    res = run(args, cwd=cwd, timeout=120)
    if res.returncode != 0:
        raise ForgeError(f"gh pr create failed: {res.stderr.strip() or res.stdout.strip()}")
    found = find_pr(repo, branch, run=run, cwd=cwd)
    if found is None:
        raise ForgeError("gh pr create succeeded but the PR could not be read back")
    return found


def edit_body(repo: str, number: int, body_file: Path, *, run: Runner = ex.run, cwd: str | None = None) -> None:
    res = run(["gh", "pr", "edit", str(number), *_repo_args(repo), "--body-file", str(body_file)], cwd=cwd, timeout=60)
    if res.returncode != 0:
        raise ForgeError(f"gh pr edit failed: {res.stderr.strip()}")


def request_review(repo: str, number: int, reviewer: str, *, run: Runner = ex.run, cwd: str | None = None) -> bool:
    handle = "@copilot" if reviewer == "copilot" else reviewer
    res = run(["gh", "pr", "edit", str(number), *_repo_args(repo), "--add-reviewer", handle], cwd=cwd, timeout=60)
    return res.returncode == 0
