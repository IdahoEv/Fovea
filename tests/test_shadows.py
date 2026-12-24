"""Which session records get no row of their own: subagents, spare workers and parked sessions."""

from __future__ import annotations

from typing import Any

import pytest

from fovea.record.query import HostState, WorkstreamEntry
from fovea.ui import shadows

WS = "ws-1"


def session(native: str, **extra: Any) -> dict[str, Any]:
    return {"id": f"claude-{native}", "tool": "claude", "native_id": native, "state": "open", **extra}


def alert(request: str = "Allow Bash?") -> dict[str, Any]:
    return {"wait_id": "w1", "cause": "permission", "request": request, "since": "2026-12-16T10:00:00Z"}


def linked(native: str, role: str = "lead", **extra: Any) -> dict[str, Any]:
    return session(native, workstream_id=WS, role=role, **extra)


def collapse(*sessions: dict[str, Any], **found: Any) -> dict[str, dict[str, Any]]:
    host = HostState(sessions=sessions, workstreams=(WorkstreamEntry(WS, "/w", "ok", {"id": WS}),))
    return {s["id"]: s for s in shadows.resolve(host, shadows.Shadows(**found)).host.sessions}


def test_a_session_with_a_recorded_parent_gets_no_row() -> None:
    assert set(collapse(linked("a"), linked("b", "helper", parent_id="claude-a"))) == {"claude-a"}


def test_a_subagent_the_agent_knows_about_gets_no_row() -> None:
    found = collapse(session("a"), session("b"), subagents=frozenset({"claude-b"}))

    assert set(found) == {"claude-a"}


def test_an_unlinked_subagent_with_an_open_alert_stays() -> None:
    assert set(collapse(session("b", parent_id="claude-a", attention=[alert()]))) == {"claude-b"}


def test_a_linked_subagents_alert_moves_to_the_lead() -> None:
    found = collapse(linked("a"), linked("b", "helper", parent_id="claude-a", attention=[alert()]))

    assert [e["request"] for e in found["claude-a"]["attention"]] == ["Allow Bash?"]
    assert set(found) == {"claude-a"}


def test_a_linked_subagent_with_an_alert_and_no_lead_stays() -> None:
    assert set(collapse(linked("b", "helper", parent_id="claude-a", attention=[alert()]))) == {"claude-b"}


def test_a_helper_nobody_spawned_stays() -> None:
    assert set(collapse(linked("a"), linked("b", "helper"))) == {"claude-a", "claude-b"}


def test_a_spare_worker_gets_no_row() -> None:
    assert collapse(session("a"), spares=frozenset({"claude-a"})) == {}


def test_a_parked_session_gives_its_link_and_purpose_to_the_job() -> None:
    parent = linked("a", purpose="implement", attention=[alert()])

    found = collapse(parent, session("b"), parked={"claude-a": "claude-b"})

    child = found["claude-b"]
    assert set(found) == {"claude-b"}
    assert (child["workstream_id"], child["role"], child["purpose"]) == (WS, "lead", "implement")
    assert len(child["attention"]) == 1


def test_a_parked_session_whose_job_has_no_record_stays() -> None:
    assert set(collapse(session("a"), parked={"claude-a": "claude-b"})) == {"claude-a"}


@pytest.mark.parametrize("own", [{"purpose": "talk"}, {"previous_id": "claude-a"}])
def test_a_job_with_a_link_decision_of_its_own_takes_no_link_from_the_parked_session(own: dict[str, str]) -> None:
    parent = linked("a", purpose="implement")

    child = collapse(parent, session("b", **own), parked={"claude-a": "claude-b"})["claude-b"]

    assert "workstream_id" not in child and child.get("purpose") == own.get("purpose")


def test_an_unlinked_subagents_alert_moves_to_its_recorded_parent() -> None:
    found = collapse(session("a"), session("b", parent_id="claude-a", attention=[alert()]))

    assert [e["request"] for e in found["claude-a"]["attention"]] == ["Allow Bash?"]
    assert set(found) == {"claude-a"}


def test_the_workstreams_lead_keeps_its_row_even_with_a_recorded_parent() -> None:
    assert set(collapse(linked("b", parent_id="claude-a"))) == {"claude-b"}
