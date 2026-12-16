"""`gh pr view` parsing into PrStatus: checks, approval, conflicts, and failure kinds."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from fovea.adapters import exec as ex
from fovea.adapters.forge import github as forge


def gh_returning(payload: dict[str, Any] | None = None, *, rc: int = 0, stderr: str = "") -> Any:
    calls: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> ex.CommandResult:
        calls.append(argv)
        return ex.CommandResult(rc, json.dumps(payload) if payload is not None else "", stderr)

    run.calls = calls  # type: ignore[attr-defined]
    return run


def view(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "number": 11, "state": "OPEN", "headRefOid": "abc123", "mergedAt": None, "isDraft": False,
        "url": "https://github.com/acme/widget/pull/11", "mergeable": "MERGEABLE", "reviewDecision": "",
        "latestReviews": [], "statusCheckRollup": [],
    }
    return {**base, **overrides}


def check_run(status: str = "COMPLETED", conclusion: str = "SUCCESS") -> dict[str, str]:
    return {"__typename": "CheckRun", "status": status, "conclusion": conclusion}


def status_context(state: str) -> dict[str, str]:
    return {"__typename": "StatusContext", "state": state}


def test_reads_one_pr_by_number_and_repo() -> None:
    run = gh_returning(view())
    status = forge.pr_status("acme/widget", 11, run=run)
    assert run.calls[0][:3] == ["gh", "pr", "view"] and "11" in run.calls[0]
    assert run.calls[0][run.calls[0].index("--repo") + 1] == "acme/widget"
    assert (status.number, status.state, status.head, status.conflicts) == (11, "open", "abc123", "clean")


@pytest.mark.parametrize(
    ("rollup", "expected"),
    [
        ([], "none"),
        ([check_run(), status_context("SUCCESS"), check_run(conclusion="SKIPPED")], "passing"),
        ([check_run(), check_run(status="IN_PROGRESS", conclusion="")], "pending"),
        ([check_run(), status_context("PENDING")], "pending"),
        ([check_run(status="IN_PROGRESS", conclusion=""), check_run(conclusion="FAILURE")], "failing"),
        ([status_context("ERROR")], "failing"),
        ([check_run(conclusion="NEW_THING")], "unknown"),
        ([check_run(conclusion="")], "unknown"),
        ([status_context("MYSTERY")], "unknown"),
        ([check_run(conclusion="NEW_THING"), check_run(conclusion="FAILURE")], "failing"),
        ([check_run(conclusion="TIMED_OUT")], "failing"),
    ],
)
def test_checks_summary(rollup: list[dict[str, str]], expected: str) -> None:
    assert forge.pr_status("acme/widget", 11, run=gh_returning(view(statusCheckRollup=rollup))).checks == expected


@pytest.mark.parametrize(
    ("decision", "reviews", "expected"),
    [
        ("APPROVED", [], "approved"),
        ("CHANGES_REQUESTED", [], "changes_requested"),
        ("REVIEW_REQUIRED", [], "review_required"),
        ("", [], "none"),
        ("", [{"state": "APPROVED"}], "approved"),
        ("", [{"state": "APPROVED"}, {"state": "CHANGES_REQUESTED"}], "changes_requested"),
        ("", [{"state": "COMMENTED"}], "none"),
    ],
)
def test_approval(decision: str, reviews: list[dict[str, str]], expected: str) -> None:
    payload = view(reviewDecision=decision, latestReviews=reviews)
    assert forge.pr_status("acme/widget", 11, run=gh_returning(payload)).approval == expected


@pytest.mark.parametrize(("mergeable", "expected"), [("MERGEABLE", "clean"), ("CONFLICTING", "conflicting"), ("UNKNOWN", "unknown")])
def test_conflicts(mergeable: str, expected: str) -> None:
    assert forge.pr_status("acme/widget", 11, run=gh_returning(view(mergeable=mergeable))).conflicts == expected


def test_merged_pr_keeps_its_merge_time() -> None:
    status = forge.pr_status("acme/widget", 11, run=gh_returning(view(state="MERGED", mergedAt="2026-12-11T10:00:00Z")))
    assert (status.state, status.merged_at) == ("merged", "2026-12-11T10:00:00Z")


@pytest.mark.parametrize(
    "stderr",
    [
        "GraphQL: API rate limit exceeded for user ID 1.",
        "HTTP 403: API rate limit exceeded for 1.2.3.4",
        "HTTP 429: Too Many Requests",
        "You have exceeded a secondary rate limit.",
    ],
)
def test_rate_limit_is_its_own_error(stderr: str) -> None:
    with pytest.raises(forge.RateLimited):
        forge.pr_status("acme/widget", 11, run=gh_returning(rc=1, stderr=stderr))


def test_other_failures_are_forge_errors() -> None:
    with pytest.raises(forge.ForgeError, match="Could not resolve to a PullRequest") as exc:
        forge.pr_status("acme/widget", 11, run=gh_returning(rc=1, stderr="GraphQL: Could not resolve to a PullRequest"))
    assert not isinstance(exc.value, forge.RateLimited)


@pytest.mark.parametrize("raised", [FileNotFoundError("gh"), subprocess.TimeoutExpired(["gh"], 20)])
def test_missing_or_hung_gh_is_a_forge_error(raised: Exception) -> None:
    def run(argv: list[str], **_: Any) -> ex.CommandResult:
        raise raised

    with pytest.raises(forge.ForgeError):
        forge.pr_status("acme/widget", 11, run=run)


def test_unparseable_output_is_a_forge_error() -> None:
    def run(argv: list[str], **_: Any) -> ex.CommandResult:
        return ex.CommandResult(0, "not json", "")

    with pytest.raises(forge.ForgeError):
        forge.pr_status("acme/widget", 11, run=run)


def test_delete_remote_branch_resolves_repo_when_slug_missing() -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> ex.CommandResult:
        calls.append(argv)
        if argv[:3] == ["gh", "repo", "view"]:
            return ex.CommandResult(0, "acme/widget\n", "")
        if argv[:4] == ["gh", "api", "-X", "DELETE"]:
            return ex.CommandResult(0, "", "")
        if argv[:2] == ["gh", "api"]:
            return ex.CommandResult(0, "abc123\n", "")
        raise AssertionError(argv)

    assert forge.delete_remote_branch("", "feat", "abc123", run=run) == ""
    assert calls[0][:3] == ["gh", "repo", "view"]
    assert "repos/acme/widget/git/ref/heads/feat" in calls[1]
    assert "repos/acme/widget/git/refs/heads/feat" in calls[2]


def test_delete_remote_branch_reports_when_repo_cannot_be_resolved() -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> ex.CommandResult:
        calls.append(argv)
        return ex.CommandResult(1, "", "not a git repository")

    assert forge.delete_remote_branch("", "feat", "abc123", run=run)
    assert len(calls) == 1
