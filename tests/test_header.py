"""The herdr header's choice of the single most urgent alert."""

from __future__ import annotations

from typing import Any

from fovea.ui import header
from fovea.ui import hidden as ui_hidden
from fovea.ui.view import Alert, Row

NOW = "2026-12-16T10:00:00Z"
LOCAL = "4f1c2a9e"
REMOTE = "9b8a7c6d"


def alert(cause: str = "question", since: str = "2026-12-16T09:55:00Z", **extra: Any) -> Alert:
    fields: dict[str, Any] = {"wait_id": "w", "cause": cause, "request": "", "since": since, "scope": "session"}
    return Alert(**{**fields, **extra})


def row(name: str, *alerts: Alert, **extra: Any) -> Row:
    group = 8
    if alerts:
        group = 1 if any(a.cause in ("permission", "question") for a in alerts) else 2
        group = 4 if all(a.cause == "quota" for a in alerts) else group
    fields: dict[str, Any] = {
        "kind": "standalone", "glyph": "◇", "agent": "claude", "name": name, "tags": (), "status": "idle",
        "group": group, "since": min((a.since for a in alerts), default=""), "alerts": alerts,
        "session_id": f"claude-{name}", "host": LOCAL, "project": "acme/widget",
    }
    return Row(**{**fields, **extra})


def chosen(*rows: Row, **options: Any) -> dict[str, Any]:
    found = header.model(list(rows), NOW, local_host=LOCAL, **options)["alert"]
    assert found is not None
    return found


def test_nothing_needing_attention_is_empty() -> None:
    assert header.model([], NOW) == {"alert": None}
    assert header.model([row("a"), row("b", ready_to_merge=True, group=3)], NOW) == {"alert": None}


def test_a_question_outranks_other_alerts_and_the_oldest_wins_among_equals() -> None:
    other = row("other", alert("review", "2026-12-16T08:00:00Z"))
    newer = row("newer", alert("permission", "2026-12-16T09:58:00Z"))
    older = row("older", alert("question", "2026-12-16T09:00:00Z"))

    assert chosen(other, newer, older)["name"] == "older"


def test_a_quota_warning_shows_only_when_nothing_else_needs_attention() -> None:
    quota = row("quota", alert("quota", "2026-12-16T08:00:00Z"))

    assert chosen(quota)["name"] == "quota"
    assert chosen(quota, row("other", alert("review")))["name"] == "other"


def test_within_a_row_the_urgent_alert_is_the_one_described() -> None:
    found = chosen(row("a", alert("review", "2026-12-16T08:00:00Z"), alert("question", request="Which DB?")))

    assert (found["cause"], found["request"], found["waiting"]) == ("Question", '"Which DB?"', "5m")


def test_the_jump_goes_to_the_session_that_raised_the_alert() -> None:
    raised = alert(session_id="claude-helper")

    assert chosen(row("a", raised))["session_id"] == "claude-helper"
    assert chosen(row("a", alert(scope="workstream")))["session_id"] == "claude-a"


def test_a_helpers_alert_is_found_under_a_quiet_parent() -> None:
    helper = row("helper", alert(session_id="claude-helper"), kind="helper")

    assert chosen(row("parent", helpers=(helper,)))["session_id"] == "claude-helper"


def test_hidden_rows_are_passed_over() -> None:
    hidden_row = row("hidden", alert(since="2026-12-16T08:00:00Z"))
    hidden = {ui_hidden.row_key(hidden_row): {"baseline": ui_hidden.baseline(hidden_row)}}

    assert chosen(hidden_row, row("shown", alert()), hidden=hidden)["name"] == "shown"


def test_a_current_alert_outranks_a_stale_one_and_a_lone_stale_one_is_marked() -> None:
    stale = row(
        "stale", alert("question", "2026-12-16T08:00:00Z"), host=REMOTE, stale=True,
        read_at="2026-12-16T09:00:00Z",
    )

    assert chosen(stale, row("current", alert("review")))["name"] == "current"
    found = chosen(stale)
    assert found["stale"] is True
    assert (found["waiting"], found["where"]) == ("2h", f"{REMOTE}, read 1h ago")


def test_another_current_host_is_named() -> None:
    found = chosen(row("a", alert(), host=REMOTE))

    assert found["where"] == REMOTE and found["host"] == REMOTE


def test_the_headline_is_the_summary_or_else_the_name() -> None:
    assert chosen(row("a", alert(), summary="Fix the login"))["headline"] == "Fix the login"
    assert chosen(row("a", alert(), summary="Fix the login", ticket="Is244"))["headline"] == "Is244 Fix the login"
    assert chosen(row("a", alert(), ticket="Is244"))["headline"] == "Is244 a"


def test_the_panels_row_name_is_used_when_given() -> None:
    assert chosen(row("a", alert()), names={f"{LOCAL}:claude-a": "Login"})["headline"] == "Login"


def test_an_alert_with_no_request_or_time_is_just_its_cause() -> None:
    found = chosen(row("a", alert(since="")))

    assert (found["cause"], found["request"], found["waiting"], found["where"]) == ("Question", "", "", "")


def test_an_undated_alert_ranks_after_a_dated_one_and_ties_break_by_name() -> None:
    undated = row("a", alert("question", ""))
    dated = row("b", alert("question", "2026-12-16T09:00:00Z"))
    assert chosen(undated, dated)["name"] == "b"

    same_time = "2026-12-16T09:00:00Z"
    assert chosen(row("z", alert("question", same_time)), row("m", alert("question", same_time)))["name"] == "m"

    mixed = row("mixed", alert("question", ""), alert("question", "2026-12-16T09:00:00Z", request="Dated?"))
    assert chosen(mixed)["request"] == '"Dated?"'


def test_a_long_request_is_cut_as_in_the_list() -> None:
    request = chosen(row("a", alert(request="x" * 200)))["request"]

    assert request == f'"{"x" * 79}…"'
