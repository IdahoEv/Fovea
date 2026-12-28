"""GitHub pull requests through the `gh` CLI."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.contracts import CommitCheck, PrFacts, PrStatus

Runner = Callable[..., ex.CommandResult]
FIELDS = "number,state,url,title,headRefOid,mergedAt,baseRefName,mergeCommit"


class ForgeError(Exception):
    pass


class RateLimited(ForgeError):
    pass


STATUS_FIELDS = (
    "number,state,headRefOid,mergedAt,isDraft,url,mergeable,reviewDecision,latestReviews,statusCheckRollup"
)
MERGE_STATUS_FIELDS = f"{STATUS_FIELDS},baseRefName"
STATUS_TIMEOUT = 20
PR_LIST_LIMIT = 1000
MERGEABLE_TRIES = 4
MERGE_RETRY_DELAY = 2.0
RATE_LIMIT_RE = re.compile(r"rate limit|HTTP 429", re.IGNORECASE)
FAILED_CONCLUSIONS = {"FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "STALE"}
FAILED_STATES = {"FAILURE", "ERROR"}
PENDING_STATES = {"PENDING", "EXPECTED"}
PASSING_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
PASSING_STATES = {"SUCCESS"}
DECISIONS = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested", "REVIEW_REQUIRED": "review_required"}


def _facts(data: dict[str, object]) -> PrFacts:
    state = str(data.get("state", "")).lower()
    raw_merge = data.get("mergeCommit")
    merge = raw_merge if isinstance(raw_merge, dict) else {}
    return PrFacts(
        number=int(str(data.get("number", 0))),
        state={"open": "open", "merged": "merged", "closed": "closed"}.get(state, state),
        url=str(data.get("url", "")),
        title=str(data.get("title", "")),
        head=str(data.get("headRefOid", "") or ""),
        head_source="remote",
        merged_at=str(data.get("mergedAt", "") or ""),
        base=str(data.get("baseRefName", "") or ""),
        merge_commit=str(merge.get("oid", "") or ""),
    )


def _repo_args(repo: str) -> list[str]:
    return ["--repo", repo] if repo else []


def find_prs(repo: str, branch: str, *, run: Runner = ex.run, cwd: str | None = None) -> list[PrFacts]:
    """Every PR (any state) whose head is `branch`."""
    res = run(
        ["gh", "pr", "list", *_repo_args(repo), "--head", branch, "--state", "all", "--limit", str(PR_LIST_LIMIT), "--json", FIELDS],
        cwd=cwd,
        timeout=60,
    )
    if res.returncode != 0:
        raise ForgeError(f"gh pr list failed: {res.stderr.strip()}")
    try:
        items = json.loads(res.stdout or "[]")
    except ValueError as exc:
        raise ForgeError(f"gh pr list printed no JSON: {exc}") from exc
    return [_facts(i) for i in items if isinstance(i, dict)]


def pr_body(repo: str, number: int, *, run: Runner = ex.run, cwd: str | None = None) -> str:
    res = run(["gh", "pr", "view", str(number), *_repo_args(repo), "--json", "body", "--jq", ".body"], cwd=cwd, timeout=60)
    if res.returncode != 0:
        raise ForgeError(f"gh pr view {number} failed: {res.stderr.strip()}")
    return res.stdout


def find_pr(repo: str, branch: str, *, run: Runner = ex.run, cwd: str | None = None) -> PrFacts | None:
    items = find_prs(repo, branch, run=run, cwd=cwd)
    open_items = [i for i in items if i.state == "open"]
    chosen = open_items or items
    return chosen[0] if chosen else None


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


@dataclass(frozen=True)
class MergePrStatus:
    number: int
    state: str
    head: str = ""
    checks: str = "unknown"
    approval: str = "unknown"
    conflicts: str = "unknown"
    draft: bool = False
    merged_at: str = ""
    url: str = ""
    base: str = ""


def _status_from_data(data: dict[str, object]) -> PrStatus:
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


def _merge_status_from_data(data: dict[str, object]) -> MergePrStatus:
    facts = _facts(data)
    return MergePrStatus(
        number=facts.number,
        state=facts.state,
        head=facts.head,
        checks=_checks(data.get("statusCheckRollup")),
        approval=_approval(data.get("reviewDecision"), data.get("latestReviews")),
        conflicts={"MERGEABLE": "clean", "CONFLICTING": "conflicting"}.get(str(data.get("mergeable", "")), "unknown"),
        draft=bool(data.get("isDraft")),
        merged_at=facts.merged_at,
        url=facts.url,
        base=facts.base,
    )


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
    return _status_from_data(data)


def _merge_retry_delay() -> float:
    for name in ("FOVEA_MERGE_RETRY_DELAY", "SYNC_GATE_RETRY_DELAY"):
        raw = os.environ.get(name, "").strip()
        if raw:
            try:
                return max(0.0, float(raw))
            except ValueError:
                continue
    return MERGE_RETRY_DELAY


def merge_pr_status(
    repo: str,
    branch: str,
    *,
    run: Runner = ex.run,
    cwd: str | None = None,
    attempts: int = MERGEABLE_TRIES,
    delay: float | None = None,
) -> MergePrStatus | None:
    """The PR for `branch`, retrying while GitHub is still computing mergeability; None when no PR exists."""
    retry_delay = _merge_retry_delay() if delay is None else delay
    fields = MERGE_STATUS_FIELDS
    data: dict[str, object] = {}
    tries = max(1, attempts)
    for attempt in range(tries):
        argv = ["gh", "pr", "view", branch, *_repo_args(repo), "--json", fields]
        try:
            res = run(argv, cwd=cwd, timeout=STATUS_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ForgeError(f"gh pr view failed: {exc}") from exc
        if res.returncode != 0:
            message = res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
            if "no pull requests found" in message.lower():
                return None
            raise (RateLimited if RATE_LIMIT_RE.search(message) else ForgeError)(
                f"gh pr view failed: {message}"
            )
        try:
            parsed = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            raise ForgeError(f"gh pr view returned unreadable output: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ForgeError("gh pr view returned unreadable output")
        data = parsed
        if str(data.get("mergeable", "")) != "UNKNOWN" or str(data.get("state", "")).upper() != "OPEN":
            break
        if attempt < tries - 1 and retry_delay > 0:
            time.sleep(retry_delay)
    return _merge_status_from_data(data)


def allowed_merge_methods(
    repo: str = "",
    *,
    run: Runner = ex.run,
    cwd: str | None = None,
) -> dict[str, bool] | None:
    argv = [
        "gh",
        "repo",
        "view",
        *([repo] if repo else []),
        "--json",
        "mergeCommitAllowed,squashMergeAllowed,rebaseMergeAllowed",
    ]
    try:
        res = run(argv, cwd=cwd, timeout=STATUS_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return {str(k): bool(v) for k, v in data.items() if isinstance(v, (bool, int))}


def merge_pr(
    repo: str,
    number: int | str,
    method: str,
    head: str,
    *,
    run: Runner = ex.run,
    cwd: str | None = None,
) -> str:
    """Merge the PR at `head`; "" on success, else GitHub's first error line."""
    argv = [
        "gh",
        "pr",
        "merge",
        str(number),
        f"--{method}",
        "--match-head-commit",
        head,
        *_repo_args(repo),
    ]
    try:
        res = run(argv, cwd=cwd, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    if res.returncode == 0:
        return ""
    lines = (res.stderr.strip() or res.stdout.strip()).splitlines()
    return lines[0] if lines else f"gh pr merge failed with exit {res.returncode}"


def pr_merge_state(
    repo: str,
    number: int | str,
    *,
    run: Runner = ex.run,
    cwd: str | None = None,
) -> str | None:
    """The PR's uppercase state per GitHub, or None when it cannot be read."""
    argv = ["gh", "pr", "view", str(number), *_repo_args(repo), "--json", "state"]
    try:
        res = run(argv, cwd=cwd, timeout=STATUS_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None
    state = str(data.get("state", "")).upper() if isinstance(data, dict) else ""
    return state or None


def _resolve_repo(repo: str, *, run: Runner = ex.run, cwd: str | None = None) -> str:
    if "/" in repo:
        return repo
    try:
        res = run(
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
            cwd=cwd,
            timeout=STATUS_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    name = res.stdout.strip() if res.returncode == 0 else ""
    return name if "/" in name else ""


def delete_remote_branch(
    repo: str,
    branch: str,
    merged_head: str,
    *,
    run: Runner = ex.run,
    cwd: str | None = None,
) -> str:
    """Delete the remote branch if it still points at the merged head; "" when gone or deleted."""
    target = _resolve_repo(repo, run=run, cwd=cwd)
    if not target:
        return "could not determine the GitHub repository for remote branch deletion"
    ref_argv = ["gh", "api", f"repos/{target}/git/ref/heads/{branch}", "--jq", ".object.sha"]
    try:
        ref = run(ref_argv, cwd=cwd, timeout=STATUS_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    if ref.returncode != 0:
        if "Not Found" in ref.stderr or "Reference does not exist" in ref.stderr:
            return ""
        lines = ref.stderr.strip().splitlines()
        return lines[0] if lines else "unknown error"
    if ref.stdout.strip() != merged_head:
        return "remote branch no longer points at the merged head"
    delete_argv = ["gh", "api", "-X", "DELETE", f"repos/{target}/git/refs/heads/{branch}"]
    try:
        res = run(delete_argv, cwd=cwd, timeout=STATUS_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    if res.returncode == 0 or "Reference does not exist" in res.stderr:
        return ""
    lines = res.stderr.strip().splitlines()
    return lines[0] if lines else "unknown error"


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


def request_reviewer(repo: str, number: int, handle: str, *, run: Runner = ex.run, cwd: str | None = None) -> None:
    """Request (or re-request) a reviewer; raises `ForgeError` with the reason when it is blocked."""
    res = run(["gh", "pr", "edit", str(number), *_repo_args(repo), "--add-reviewer", handle], cwd=cwd, timeout=60)
    if res.returncode != 0:
        raise ForgeError(f"review request failed: {res.stderr.strip() or res.stdout.strip() or 'unknown error'}")


def post_pr_comment(repo: str, number: int, body: str, *, run: Runner = ex.run, cwd: str | None = None) -> None:
    """Post a PR comment; raises `ForgeError` with the reason when it fails."""
    res = run(["gh", "pr", "comment", str(number), *_repo_args(repo), "--body", body], cwd=cwd, timeout=60)
    if res.returncode != 0:
        raise ForgeError(f"review request comment failed: {res.stderr.strip() or res.stdout.strip() or 'unknown error'}")


def dispatch_review_workflow(
    repo: str, workflow: str, number: int, *, run: Runner = ex.run, cwd: str | None = None
) -> None:
    """Run a review workflow against a PR; raises `ForgeError` when the repo has none by that name or it fails."""
    probe = run(["gh", "workflow", "view", workflow, *_repo_args(repo)], cwd=cwd, timeout=60)
    if probe.returncode != 0:
        detail = probe.stderr.strip() or probe.stdout.strip()
        if "could not find any workflows" in detail:
            raise ForgeError(f"no {workflow} workflow in this repo")
        raise ForgeError(f"could not look up the {workflow} workflow: {detail or 'unknown error'}")
    res = run(["gh", "workflow", "run", workflow, *_repo_args(repo), "-f", f"pr_number={number}"], cwd=cwd, timeout=60)
    if res.returncode != 0:
        raise ForgeError(f"{workflow} dispatch failed: {res.stderr.strip() or 'unknown error'}")


def close_pr(repo: str, number: int, *, run: Runner = ex.run, cwd: str | None = None) -> None:
    """Close a pull request without merging it."""
    res = run(["gh", "pr", "close", str(number), *_repo_args(repo)], cwd=cwd, timeout=60)
    if res.returncode != 0:
        raise ForgeError(f"gh pr close failed: {res.stderr.strip()}")


def _check_run_status(item: dict[str, object]) -> str:
    conclusion = str(item.get("conclusion", "") or "").upper()
    completed = str(item.get("status", "")).upper() == "COMPLETED"
    if conclusion in FAILED_CONCLUSIONS:
        return "failing"
    if not completed:
        return "pending"
    return "passing" if conclusion in PASSING_CONCLUSIONS else "unknown"


def _status_context_state(item: dict[str, object]) -> str:
    state = str(item.get("state", "")).upper()
    if state in FAILED_STATES:
        return "failing"
    if state in PENDING_STATES:
        return "pending"
    return "passing" if state in PASSING_STATES else "unknown"


def _gh_api_json(endpoint: str, *, run: Runner, cwd: str | None) -> dict[str, object]:
    try:
        res = run(["gh", "api", endpoint], cwd=cwd, timeout=STATUS_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ForgeError(f"gh api {endpoint} failed: {exc}") from exc
    if res.returncode != 0:
        message = res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
        raise (RateLimited if RATE_LIMIT_RE.search(message) else ForgeError)(
            f"gh api {endpoint} failed: {message}"
        )
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ForgeError(f"gh api {endpoint} returned unreadable output: {exc}") from exc
    if not isinstance(data, dict):
        raise ForgeError(f"gh api {endpoint} returned unreadable output")
    return data


def commit_checks(
    repo: str,
    sha: str,
    *,
    run: Runner = ex.run,
    cwd: str | None = None,
) -> list[CommitCheck]:
    """Read check runs and legacy commit statuses for a commit SHA."""
    target = _resolve_repo(repo, run=run, cwd=cwd)
    if not target:
        raise ForgeError("could not determine the GitHub repository for commit checks")
    checks: list[CommitCheck] = []
    runs_data = _gh_api_json(f"repos/{target}/commits/{sha}/check-runs", run=run, cwd=cwd)
    raw_runs = runs_data.get("check_runs")
    if isinstance(raw_runs, list):
        for item in raw_runs:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "") or "unnamed check")
            url = str(item.get("html_url", "") or item.get("details_url", "") or "")
            checks.append(CommitCheck(name=name, status=_check_run_status(item), url=url))
    status_data = _gh_api_json(f"repos/{target}/commits/{sha}/status", run=run, cwd=cwd)
    raw_statuses = status_data.get("statuses")
    if isinstance(raw_statuses, list):
        for item in raw_statuses:
            if not isinstance(item, dict):
                continue
            name = str(item.get("context", "") or "unnamed status")
            url = str(item.get("target_url", "") or "")
            checks.append(CommitCheck(name=name, status=_status_context_state(item), url=url))
    return checks
