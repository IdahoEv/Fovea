"""Generated display tags (ADR-0003 generated displays; workstream-schema.md)."""

from __future__ import annotations

from typing import Any

import pytest

from fovea.ui.tags import format_tags, is_done, review_group, session_tags, workstream_tags

T0 = "2026-11-30T10:00:00Z"
T1 = "2026-11-30T11:00:00Z"
T2 = "2026-11-30T12:00:00Z"


def ws(**over: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {"stage": "plan", "stage_updated_at": T0, "reviews": [], "prs": [], "attention": []}
    rec.update(over)
    return rec


def review(source: str, status: str, rnd: int, at: str = T0, reviewer: str = "") -> dict[str, Any]:
    r: dict[str, Any] = {"source": source, "status": status, "round": rnd, "updated_at": at}
    if reviewer:
        r["reviewer"] = reviewer
    return r


def test_plan_and_wip_never_show_planned_review_tags() -> None:
    planned = [review("local", "planned", 0), review("github", "planned", 0)]
    assert workstream_tags(ws(stage="plan", reviews=planned), attention=False) == ["PLAN"]
    assert workstream_tags(ws(stage="wip", reviews=planned), attention=False) == ["WIP"]


@pytest.mark.parametrize(
    ("reviews", "group"),
    [
        ([review("local", "accepted", 2), review("github", "running", 1)], "L2✓ G1"),
        ([review("local", "planned", 0), review("github", "planned", 0)], "L- G-"),
        (
            [
                review("github", "accepted", 2, reviewer="coderabbit"),
                review("github", "running", 1, reviewer="bugbot"),
                review("local", "accepted", 3),
            ],
            "L3✓ G2",
        ),
        ([review("human", "accepted", 1)], "H1✓"),
    ],
)
def test_review_group_one_tag_per_source(reviews: list[dict[str, Any]], group: str) -> None:
    rec = ws(stage="review", reviews=reviews)
    assert review_group(rec) == group
    assert workstream_tags(rec, attention=False) == [group]


def test_attention_and_open_pr_tags() -> None:
    rec = ws(stage="wip", prs=[{"number": 3, "state": "open"}])
    assert format_tags(workstream_tags(rec, attention=True)) == "[!][WIP][PR]"
    assert format_tags(workstream_tags(rec, attention=False, ready_to_merge=True)) == "[!][WIP][PR]"


def test_done_replaces_stage_and_pr_after_merge() -> None:
    merged = [{"number": 3, "state": "merged", "merged_at": T1}]
    rec = ws(stage="review", stage_updated_at=T0, prs=merged, reviews=[review("local", "accepted", 2, T0)])
    assert is_done(rec)
    assert workstream_tags(rec, attention=False) == ["DONE"]


def test_done_stage_written_after_merge_is_done() -> None:
    rec = ws(stage="done", stage_updated_at=T2, prs=[{"number": 3, "state": "merged", "merged_at": T1}])
    assert workstream_tags(rec, attention=False) == ["DONE"]


def test_work_after_merge_is_not_done_and_old_acceptances_count_as_planned() -> None:
    merged = [{"number": 3, "state": "merged", "merged_at": T1}]
    later_stage = ws(stage="wip", stage_updated_at=T2, prs=merged)
    assert not is_done(later_stage)
    assert workstream_tags(later_stage, attention=False) == ["WIP"]

    later_review = ws(
        stage="review", stage_updated_at=T0, prs=merged,
        reviews=[review("local", "accepted", 2, T0), review("github", "running", 1, T2)],
    )
    assert not is_done(later_review)
    assert review_group(later_review) == "L- G1"


def test_second_pr_open_is_not_done() -> None:
    rec = ws(stage="wip", prs=[{"number": 3, "state": "merged", "merged_at": T1}, {"number": 4, "state": "open"}])
    assert not is_done(rec)
    assert workstream_tags(rec, attention=False) == ["WIP", "PR"]


def test_session_purpose_tags() -> None:
    assert session_tags({"purpose": "talk"}) == ["TALK"]
    assert session_tags({"purpose": "iterate", "attention": [{"wait_id": "w", "since": T0}]}) == ["!", "ITERATE"]
    assert session_tags({"purpose": "walkthrough"}) == ["WALK"]
    assert session_tags({"purpose": "implement"}) == []
