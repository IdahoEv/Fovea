"""Merge readiness from the PR cache: one case per condition (UI design, Merge readiness)."""

from __future__ import annotations

from typing import Any

import pytest

from fovea.ui import view

NOW = "2026-12-11T10:05:00Z"
READ = "2026-12-11T10:04:00Z"
ACCEPTED = {"source": "local", "status": "accepted", "round": 1, "updated_at": "2026-12-11T09:00:00Z"}


def record(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"prs": [{"number": 11, "state": "open"}], "reviews": [dict(ACCEPTED)]}
    return {**base, **overrides}


def cache(read_at: str = READ, **pr: Any) -> dict[str, Any]:
    fields = {"state": "open", "head": "h1", "checks": "passing", "approval": "approved", "conflicts": "clean",
              "draft": False, "merged_at": "", "url": ""}
    return {"schema_version": 0, "repo": "acme/widget", "number": 11, "attempted_at": read_at, "read_at": read_at,
            "pr": {**fields, **pr}}


REQUIRE_ALL = {f"merge.conditions.{c}.required": True for c in ("checks", "approval", "clean")}


def readiness(rec: dict[str, Any], entry: dict[str, Any] | None, values: dict[str, Any] | None = None) -> view.Readiness:
    return view.merge_readiness(rec, values or {}, entry, NOW)


def test_everything_current_and_passing_is_ready() -> None:
    result = readiness(record(), cache(), REQUIRE_ALL)
    assert result == view.Readiness(ready=True, remaining=(), waiting_on_teammate=False)


def test_no_open_pr_is_not_ready() -> None:
    assert readiness(record(prs=[]), cache()).remaining == ("open a PR",)


def test_unaccepted_review_remains() -> None:
    planned = {**ACCEPTED, "status": "planned"}
    assert readiness(record(reviews=[planned]), cache()).remaining == ("local review",)


def test_named_reviewer_requirement_ignores_an_unnamed_entry() -> None:
    values = {"reviews.local.source": "local", "reviews.local.reviewer": "security-audit",
              "reviews.local.enabled": True}
    assert readiness(record(), cache(), values).remaining == ("local/security-audit review",)


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (None, "GitHub state not read yet"),
        (cache(read_at="2026-12-11T09:55:00Z"), "GitHub state 10m old"),
        ({**cache(), "attempted_at": NOW, "error": "gh pr view failed: offline"},
         "GitHub refresh failed (gh pr view failed: offline); last read 1m ago"),
        ({"schema_version": 0, "attempted_at": NOW, "error": "gh pr view failed: offline"},
         "GitHub refresh failed (gh pr view failed: offline); never read"),
    ],
)
def test_unavailable_github_never_produces_current_readiness(entry: dict[str, Any] | None, reason: str) -> None:
    for values in ({}, REQUIRE_ALL):
        result = readiness(record(), entry, values)
        assert not result.ready and not result.waiting_on_teammate
        assert result.remaining == (reason,)


@pytest.mark.parametrize("source", ["push", "remote"])
def test_a_push_after_the_pr_opened_does_not_block_readiness(source: str) -> None:
    opened_at_h1 = record(prs=[{"number": 11, "state": "open", "head": "h1", "head_source": source}])
    assert readiness(opened_at_h1, cache(head="h2")).ready


@pytest.mark.parametrize(("state", "reason"), [("merged", "PR merged on GitHub"), ("closed", "PR closed on GitHub")])
def test_pr_no_longer_open_on_github(state: str, reason: str) -> None:
    assert readiness(record(), cache(state=state)).remaining == (reason,)


def test_draft_pr_remains() -> None:
    assert readiness(record(), cache(draft=True)).remaining == ("PR is a draft",)


@pytest.mark.parametrize(
    ("checks", "reason"),
    [("failing", "checks failing"), ("pending", "checks pending"), ("none", "no checks reported"),
     ("unknown", "checks unknown")],
)
def test_required_checks(checks: str, reason: str) -> None:
    values = {"merge.conditions.checks.required": True}
    assert readiness(record(), cache(checks=checks), values).remaining == (reason,)
    assert readiness(record(), cache(checks=checks)).ready


@pytest.mark.parametrize(
    ("conflicts", "reason"), [("conflicting", "merge conflicts"), ("unknown", "conflicts unknown")]
)
def test_required_clean(conflicts: str, reason: str) -> None:
    values = {"merge.conditions.clean.required": True}
    assert readiness(record(), cache(conflicts=conflicts), values).remaining == (reason,)


@pytest.mark.parametrize("approval", ["review_required", "none"])
def test_waiting_only_on_a_teammate_says_so_without_being_ready(approval: str) -> None:
    values = {"merge.conditions.approval.required": True}
    result = readiness(record(), cache(approval=approval), values)
    assert result == view.Readiness(ready=False, remaining=("teammate approval",), waiting_on_teammate=True)


def test_teammate_wait_alongside_other_work_is_not_a_teammate_wait() -> None:
    result = readiness(record(), cache(approval="none", checks="failing"), REQUIRE_ALL)
    assert result.remaining == ("checks failing", "teammate approval") and not result.waiting_on_teammate


@pytest.mark.parametrize(
    ("approval", "reason"), [("changes_requested", "changes requested"), ("unknown", "approval unknown")]
)
def test_required_approval_other_states(approval: str, reason: str) -> None:
    values = {"merge.conditions.approval.required": True}
    result = readiness(record(), cache(approval=approval), values)
    assert result.remaining == (reason,) and not result.waiting_on_teammate
