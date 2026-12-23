"""The herdr panel's model, jump resolution and footer text, from fixtures."""

from __future__ import annotations

from typing import Any

import pytest

from fovea.ui import jump, panel, triage
from fovea.ui.view import Row

NOW = "2026-12-16T10:00:00Z"
LOCAL = "4f1c2a9e0b7d4c3e8a6f5b2d1c0e9f8a"
REMOTE = "9b8a7c6d5e4f30211203f4e5d6c7b8a9"


def session(native: str, **extra: Any) -> dict[str, Any]:
    return {"schema_version": 0, "id": f"claude-{native}", "tool": "claude", "native_id": native,
            "state": "open", "cwd": "/w/repo", "repo": "acme/widget", "started_at": NOW,
            "updated_at": NOW, **extra}


def workstream(ident: str) -> dict[str, Any]:
    return {"id": ident, "path": "/w/repo", "status": "ok", "reason": "",
            "record": {"schema_version": 0, "id": ident, "slug": "add-widget", "stage": "wip"}}


def snapshot(host: str, sessions: list[dict[str, Any]], *, read_at: str = NOW, **extra: Any) -> dict[str, Any]:
    checks = [{"session_id": s["id"], "state": "running"} for s in sessions]
    return {"schema_version": 0, "host_id": host, "read_at": read_at, "sessions": sessions,
            "running_checks": checks, "workstreams": [], **extra}


def model(*snapshots: dict[str, Any], **options: Any) -> dict[str, Any]:
    rows = triage.build(list(snapshots), now=NOW, dir_exists=lambda _: True)
    return panel.model(rows, NOW, **options)


def alert() -> list[dict[str, str]]:
    return [{"wait_id": "w1", "cause": "question", "request": "Which DB?", "since": NOW}]


def test_needs_you_entries_come_first_and_are_marked() -> None:
    [section] = model(snapshot(LOCAL, [session("a"), session("b", attention=alert())]))["sections"]

    assert [(e["session_id"], e["needs_you"]) for e in section["entries"]] == [
        ("claude-b", True), ("claude-a", False)
    ]
    assert section["entries"][0]["outcome"].startswith('· question "Which DB?"')


def test_entries_carry_attention_and_non_alert_tags_separately() -> None:
    snap = snapshot(LOCAL, [session("a", purpose="talk", attention=alert())])

    [entry] = model(snap)["sections"][0]["entries"]

    assert (entry["attention"], entry["tags"], entry["tool"], entry["kind"]) == ("[!]", "[TALK]", "claude", "standalone")


def test_role_carries_session_purpose_and_label_prefers_ticket() -> None:
    found = model(snapshot(LOCAL, [session("a", purpose="governor")]))
    [session_entry] = found["sections"][0]["entries"]
    row = Row(kind="workstream", glyph="≋", agent="claude", name="add widget", tags=(), status="working", group=6,
              role="implement", ticket="Is7")
    [workstream_entry] = panel.model([row], NOW)["sections"][0]["entries"]

    assert (session_entry["role"], session_entry["ticket"], session_entry["label"]) == ("governor", "", "Governor")
    assert (workstream_entry["role"], workstream_entry["ticket"], workstream_entry["label"]) == (
        "implement", "Is7", "Is7"
    )


def test_workstream_and_helper_roles_come_from_their_sessions() -> None:
    linked = {"workstream_id": "ws-0123456789ab"}
    snap = snapshot(
        LOCAL,
        [session("lead", role="lead", purpose="implement", **linked),
         session("h1", role="helper", purpose="talk", **linked)],
    )
    snap["workstreams"] = [workstream("ws-0123456789ab")]

    [entry] = model(snap)["sections"][0]["entries"]

    assert (entry["role"], entry["helpers"][0]["role"]) == ("implement", "talk")


def test_grouping_gives_one_titled_section_per_host() -> None:
    found = model(snapshot(LOCAL, [session("a")]), snapshot(REMOTE, [session("b")]), group_by="host")

    assert sorted(s["title"] for s in found["sections"]) == ["4f1c2a9e", "9b8a7c6d"]
    assert found["hosts"] == ["4f1c2a9e", "9b8a7c6d"] and found["projects"] == ["acme/widget"]


def test_every_entry_and_helper_names_its_project() -> None:
    linked = {"workstream_id": "ws-0123456789ab"}
    snap = snapshot(
        LOCAL, [session("lead", role="lead", **linked), session("h", role="helper", **linked)],
        workstreams=[workstream("ws-0123456789ab")], projects={"ws-0123456789ab": "acme/widget"},
    )

    [entry] = model(snap)["sections"][0]["entries"]

    assert entry["project"] == "acme/widget"
    assert [h["project"] for h in entry["helpers"]] == ["acme/widget"]


def test_helpers_are_collapsed_unless_they_need_you() -> None:
    linked = {"workstream_id": "ws-0123456789ab"}
    snap = snapshot(
        LOCAL,
        [session("lead", role="lead", **linked), session("h1", role="helper", **linked),
         session("h2", role="helper", attention=alert(), **linked)],
    )
    snap["workstreams"] = [workstream("ws-0123456789ab")]

    [entry] = model(snap)["sections"][0]["entries"]

    assert [(h["session_id"], h["always_shown"]) for h in entry["helpers"]] == [
        ("claude-h1", False), ("claude-h2", True)
    ]


def test_a_helper_opens_its_own_detail() -> None:
    linked = {"workstream_id": "ws-0123456789ab"}
    snap = snapshot(LOCAL, [session("lead", role="lead", **linked), session("h1", role="helper", **linked)])
    snap["workstreams"] = [workstream("ws-0123456789ab")]

    [entry] = model(snap)["sections"][0]["entries"]

    assert (entry["detail_id"], entry["helpers"][0]["detail_id"]) == ("ws-0123456789ab", "claude-h1")


def test_unlinked_worktrees_are_told_apart_by_host_and_only_local_ones_have_detail() -> None:
    worktrees = [{"path": "/w/loose", "branch": "loose", "repo": "acme/widget"}]
    found = model(
        snapshot(LOCAL, [], unlinked_worktrees=worktrees), snapshot(REMOTE, [], unlinked_worktrees=worktrees),
        local_host=LOCAL[:8],
    )

    entries = {e["host"]: e for s in found["sections"] for e in s["entries"]}
    assert entries[LOCAL[:8]]["key"] != entries[REMOTE[:8]]["key"]
    assert (entries[LOCAL[:8]]["detail_id"], entries[REMOTE[:8]]["detail_id"]) == ("/w/loose", "")
    assert entries[LOCAL[:8]]["label"] == ""


def test_entries_name_their_remove_id_and_hidden_rows_filter_in_the_model() -> None:
    from fovea.ui import hidden as ui_hidden

    linked = {"workstream_id": "ws-0123456789ab"}
    snap = snapshot(
        LOCAL, [session("lead", role="lead", **linked), session("h", role="helper", **linked)],
        workstreams=[workstream("ws-0123456789ab")],
    )
    rows = triage.build([snap], now=NOW, dir_exists=lambda _: True)
    helper = rows[0].helpers[0]
    helper_hidden = {ui_hidden.row_key(helper): {"baseline": ui_hidden.baseline(helper)}}

    omitted = panel.model(rows, NOW, hidden=helper_hidden)
    assert omitted["sections"][0]["entries"][0]["helpers"] == []
    shown = panel.model(rows, NOW, hidden=helper_hidden, show_hidden=True)
    helper_entry = shown["sections"][0]["entries"][0]["helpers"][0]
    assert (helper_entry["hidden"], helper_entry["remove_id"]) == (True, "claude-h")

    row_hidden = {ui_hidden.row_key(rows[0]): {"baseline": ui_hidden.baseline(rows[0])}}
    assert panel.model(rows, NOW, hidden=row_hidden)["sections"] == []
    [entry] = panel.model(rows, NOW, hidden=row_hidden, show_hidden=True)["sections"][0]["entries"]
    assert (entry["hidden"], entry["remove_id"]) == (True, "ws-0123456789ab")


def test_stale_entries_form_their_own_section_without_a_terminal() -> None:
    joins = [{"session_id": "claude-b", "terminal": "t3", "status": "working", "status_at": NOW}]
    found = model(
        snapshot(LOCAL, [session("a")]),
        snapshot(REMOTE, [session("b")], read_at="2026-12-16T01:00:00Z", joins=joins),
    )

    current, stale = found["sections"]
    assert (stale["title"], stale["stale"]) == ("Stale", True)
    assert stale["entries"][0]["terminal"] == "" and "read 9h ago" in stale["entries"][0]["status"]
    assert current["entries"][0]["stale"] is False


def test_the_entry_name_uses_the_panel_row_name_given() -> None:
    found = model(snapshot(LOCAL, [session("a")]), names={f"{LOCAL[:8]}:claude-a": "Is7  custom"})

    assert found["sections"][0]["entries"][0]["name"] == "Is7  custom"


def test_the_entry_detail_uses_the_panel_row_detail_given() -> None:
    found = model(
        snapshot(LOCAL, [session("a")]),
        details={f"{LOCAL[:8]}:claude-a": "/w/repo · custom detail"},
    )

    assert found["sections"][0]["entries"][0]["detail"] == "/w/repo · custom detail"


def test_entries_carry_state_last_seen_and_status_text() -> None:
    snap = snapshot(LOCAL, [session("a", activity={"value": "working", "updated_at": "2026-12-16T09:40:00Z"})])

    [entry] = model(snap)["sections"][0]["entries"]

    assert (entry["state"], entry["last_seen"], entry["status"]) == ("working", "20m", "working 20m")


def resume(tool: str, native: str) -> str:
    return f"{tool} --resume {native}"


def resolve(join: dict[str, str] | None, **options: Any) -> jump.Target:
    return jump.resolve(session("a"), join, resume=resume, **options)


def test_a_verified_local_join_jumps_to_its_terminal() -> None:
    assert resolve({"terminal": "t3"}).terminal == "t3"


def test_a_remote_join_is_addressed_on_its_owning_machine() -> None:
    assert resolve({"terminal": "t3"}, machine="tower").terminal == "tower/t3"


@pytest.mark.parametrize(("join", "reason"), [
    (None, "no verified herdr terminal"),
    ({"ambiguous": "several terminals match this session"}, "several terminals match this session"),
])
def test_a_missing_or_ambiguous_join_offers_resume_with_a_warning(join: Any, reason: str) -> None:
    found = resolve(join, running="running")

    assert (found.terminal, found.reason) == ("", reason)
    assert found.command == "cd /w/repo && claude --resume a" and "second copy" in found.warning


def test_a_stopped_session_resumes_in_its_folder_without_a_warning() -> None:
    found = resolve(None, running="not_running")

    assert (found.command, found.warning) == ("cd /w/repo && claude --resume a", "")


def test_stale_data_never_jumps() -> None:
    found = resolve({"terminal": "t3"}, machine="tower", stale="tower is unreachable")

    assert (found.terminal, found.reason) == ("", "tower is unreachable")


def test_a_background_session_on_this_host_attaches_by_job_id() -> None:
    assert resolve({"job": "j7"}).command == "claude attach j7"


def test_a_remote_command_names_the_host_and_folder_to_run_it_in() -> None:
    assert resolve({"job": "j7"}, machine="tower").command == "on tower: claude attach j7"
    assert resolve(None, machine="tower").command == "on tower: cd /w/repo && claude --resume a"
