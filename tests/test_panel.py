"""The herdr panel's model, jump resolution and footer text, from fixtures."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fovea.record.query import WorkstreamEntry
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


def test_a_governor_session_is_tagged_in_the_panel() -> None:
    found = model(snapshot(LOCAL, [session("a", purpose="governor")]))

    [entry] = found["sections"][0]["entries"]

    assert (entry["role"], entry["tags"]) == ("governor", "[GOV]")


def test_the_ticket_leads_the_name() -> None:
    row = Row(kind="workstream", glyph="≋", agent="claude", name="add widget", tags=("WIP",), status="working",
              group=6, ticket="Is7")

    [bare] = panel.model([row], NOW)["sections"][0]["entries"]
    [named] = panel.model([row], NOW, names={panel.key_of(row): "widget goal"})["sections"][0]["entries"]

    assert (bare["name"], named["name"]) == ("Is7 add widget", "Is7 widget goal")
    assert "label" not in bare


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
    found = model(
        snapshot(LOCAL, [session("a")], machine="laptop"), snapshot(REMOTE, [session("b")], machine="tower"),
        group_by="host",
    )

    assert sorted(s["title"] for s in found["sections"]) == ["laptop", "tower"]
    assert [h["name"] for h in found["hosts"]] == ["laptop", "tower"] and found["projects"] == ["acme/widget"]


def test_grouping_by_agent_names_missing_keeps_helpers_nested_and_stale_separate() -> None:
    lead = Row(
        kind="workstream", glyph="≋", agent="claude", name="lead", tags=(), status="working", group=1,
        workstream_id="ws-0123456789ab", host=LOCAL[:8],
        helpers=(Row(kind="helper", glyph="↳", agent="codex", name="h1", tags=(), status="working", group=1,
                     session_id="codex-h1", host=LOCAL[:8]),),
    )
    unverified = Row(kind="standalone", glyph="●", agent="claude?", name="unverified", tags=(), status="unknown",
                     group=3, session_id="claude-u", host=LOCAL[:8])
    bare = Row(kind="worktree", glyph="○", agent="", name="loose", tags=(), status="idle", group=2,
               path="/w/loose", host=LOCAL[:8])
    old = Row(kind="standalone", glyph="●", agent="claude?", name="old", tags=(), status="unknown", group=8,
              session_id="claude-old", host=REMOTE[:8], stale=True, read_at=NOW)
    found = panel.model([lead, unverified, bare, old], NOW, group_by="agent")

    assert [(s["title"], s["stale"], [e["name"] for e in s["entries"]]) for s in found["sections"]] == [
        ("claude", False, ["lead", "unverified"]),
        ("(no agent)", False, ["loose"]),
        ("Stale", True, ["old"]),
    ]
    assert found["sections"][0]["entries"][1]["agent"] == "claude?"
    assert [h["session_id"] for h in found["sections"][0]["entries"][0]["helpers"]] == ["codex-h1"]


def test_grouping_by_kind_keeps_helpers_nested_and_stale_separate() -> None:
    lead = Row(
        kind="workstream", glyph="≋", agent="claude", name="lead", tags=(), status="working", group=1,
        workstream_id="ws-0123456789ab", host=LOCAL[:8],
        helpers=(Row(kind="helper", glyph="↳", agent="claude", name="h1", tags=(), status="working", group=1,
                     session_id="claude-h1", host=LOCAL[:8]),),
    )
    solo = Row(kind="standalone", glyph="●", agent="claude", name="solo", tags=(), status="idle", group=2,
               session_id="claude-solo", host=LOCAL[:8])
    old = Row(kind="worktree", glyph="○", agent="", name="old", tags=(), status="unknown", group=8,
              path="/w/old", host=REMOTE[:8], stale=True, read_at=NOW)
    found = panel.model([lead, solo, old], NOW, group_by="kind")

    assert [(s["title"], s["stale"], [e["name"] for e in s["entries"]]) for s in found["sections"]] == [
        ("workstream", False, ["lead"]),
        ("standalone", False, ["solo"]),
        ("Stale", True, ["old"]),
    ]
    assert [h["session_id"] for h in found["sections"][0]["entries"][0]["helpers"]] == ["claude-h1"]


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
    (None, "it runs outside herdr"),
    ({"ambiguous": "several terminals match this session"}, "several terminals match this session"),
])
def test_a_missing_or_ambiguous_join_offers_resume_with_a_warning(join: Any, reason: str) -> None:
    found = resolve(join, running="running")

    assert (found.terminal, found.reason) == ("", reason)
    assert found.command == "cd /w/repo && claude --resume a" and "second copy" in found.warning


def test_a_stopped_session_resumes_in_its_folder_without_a_warning() -> None:
    found = resolve(None, running="not_running")

    assert (found.command, found.warning) == ("cd /w/repo && claude --resume a", "")


@pytest.mark.parametrize(("extra", "running"), [({"state": "ended"}, "unknown"), ({}, "not_running")])
def test_an_ended_session_says_so_and_how_to_resume_it(extra: dict[str, str], running: str) -> None:
    found = jump.resolve(session("a", **extra), None, resume=resume, running=running)

    assert (found.reason, found.command) == ("this session has ended", "cd /w/repo && claude --resume a")


@pytest.mark.parametrize("running", ["running", "unknown"])
def test_a_finished_recorded_terminal_is_reported_gone(running: str) -> None:
    assert resolve({"gone": "t3"}, running=running).reason == "its terminal is gone"


def test_a_session_with_a_herdr_terminal_that_did_not_join_is_only_unverified() -> None:
    recorded = session("a", herdr={"core_id": "c", "terminal": "t3"})

    assert jump.resolve(recorded, None, resume=resume, running="running").reason == "no verified herdr terminal"
    assert resolve(None).reason == "no verified herdr terminal"


def entry_of(status: str = "ok", **changes: Any) -> WorkstreamEntry:
    return replace(WorkstreamEntry("ws-1", "/w/my repo", status, {"id": "ws-1"}), **changes)


@pytest.mark.parametrize(("machine", "command"), [
    ("", "fovea takeover --dir '/w/my repo'"), ("tower", "on tower: fovea takeover --dir '/w/my repo'"),
])
def test_a_workstream_without_a_session_says_how_to_give_it_one(machine: str, command: str) -> None:
    found = jump.unstaffed(entry_of(), machine=machine)

    assert (found.reason, found.command, found.argv) == ("this workstream has no agent", command, ())


@pytest.mark.parametrize(("entry", "reason", "command"), [
    (entry_of("gone"), "this workstream's worktree is missing", "fovea drop ws-1"),
    (entry_of("unreadable", reason="bad JSON"), "this workstream's record is unreadable: bad JSON", ""),
    (entry_of(cleanup={"base_worktree": "/w/base", "branch": "b"}),
     "this workstream is finished and waiting for cleanup", "fovea finish --dir '/w/my repo'"),
    (entry_of("gone", path="/w/repo.replaced-ws-1", cleanup={"base_worktree": "/w/base", "branch": "b"}),
     "this workstream is finished and waiting for cleanup", "fovea finish --dir /w/base --branch b"),
])
def test_a_workstream_that_cannot_be_taken_over_says_why(
    entry: WorkstreamEntry, reason: str, command: str
) -> None:
    found = jump.unstaffed(entry)

    assert (found.reason, found.command) == (reason, command)


def test_a_stale_report_says_nothing_about_a_workstreams_agent() -> None:
    found = jump.unstaffed(entry_of(), machine="tower", stale="tower is unreachable")

    assert (found.reason, found.command) == ("tower is unreachable", "")


def test_a_stopped_session_is_not_listed_as_working_in_a_worktree() -> None:
    snap = snapshot(LOCAL, [session("a", cwd="/w/other")], unlinked_worktrees=[{"path": "/w/other", "branch": "b"}])
    snap["running_checks"][0]["state"] = "not_running"

    entries = model(snap)["sections"][0]["entries"]

    assert [(e["kind"], e["outcome"]) for e in entries] == [("worktree", "")]


def test_stale_data_never_jumps() -> None:
    found = resolve({"terminal": "t3"}, machine="tower", stale="tower is unreachable")

    assert (found.terminal, found.reason) == ("", "tower is unreachable")


def test_a_background_session_on_this_host_attaches_by_job_id() -> None:
    assert resolve({"job": "j7"}).command == "claude attach j7"


def test_a_background_session_on_this_host_opens_attached_to_its_job() -> None:
    assert resolve({"job": "j7"}).argv == ("claude", "attach", "j7")


def test_an_opencode_session_without_a_pane_opens_on_the_shared_server(tmp_path: Path) -> None:
    opencode = {**session("a"), "tool": "opencode", "cwd": str(tmp_path)}
    found = jump.resolve(opencode, None, resume=resume)

    assert (found.argv, found.folder) == (("opencode", "--session", "a"), str(tmp_path))
    assert jump.resolve({**opencode, "cwd": "/gone"}, None, resume=resume).folder == ""


@pytest.mark.parametrize(("join", "options"), [
    ({"terminal": "t3"}, {}),
    ({"ambiguous": "several terminals match this session"}, {"machine": "tower"}),
    ({"job": "j7"}, {"machine": "tower", "stale": "tower is unreachable"}),
    ({"ambiguous": "several terminals report this session"}, {}),
    (None, {"stale": "old report"}),
    (None, {"running": "removed"}),
])
def test_nothing_is_opened_when_a_second_copy_or_wrong_host_could_result(join: Any, options: dict[str, Any]) -> None:
    assert jump.resolve({**session("a"), "tool": "opencode"}, join, resume=resume, **options).argv == ()


@pytest.mark.parametrize(("tool", "join", "argv"), [
    ("claude", {"job": "j7"}, ("claude", "attach", "j7")),
    ("opencode", None, ("opencode", "--session", "a")),
])
def test_a_viewable_session_on_another_host_opens_there(tool: str, join: Any, argv: tuple[str, ...]) -> None:
    found = jump.resolve({**session("a"), "tool": tool}, join, resume=resume, machine="tower")

    assert (found.argv[-len(argv):], found.machine, found.folder) == (argv, "tower", "")


@pytest.mark.parametrize("removed", [False, True])
def test_a_view_on_another_host_runs_in_the_session_folder_while_it_exists(tmp_path: Path, removed: bool) -> None:
    folder, start, tools = tmp_path / "it's here", tmp_path / "start", tmp_path / "bin"
    for made in (start, tools, *(() if removed else (folder,))):
        made.mkdir()
    (tools / "claude").write_text('#!/bin/sh\npwd\necho "$@"\n')
    (tools / "claude").chmod(0o755)
    found = jump.resolve({**session("a"), "cwd": str(folder)}, {"job": "j7"}, resume=resume, machine="tower")

    ran = subprocess.run(
        found.argv, cwd=start, env={"PATH": f"{tools}:/usr/bin:/bin"}, capture_output=True, text=True, check=True
    )

    assert ran.stdout.splitlines() == [str(start if removed else folder), "attach j7"]


def test_an_agent_that_would_have_to_resume_is_not_opened() -> None:
    assert resolve(None, running="not_running").argv == ()


def test_a_remote_command_names_the_host_and_folder_to_run_it_in() -> None:
    assert resolve({"job": "j7"}, machine="tower").command == "on tower: claude attach j7"
    assert resolve(None, machine="tower").command == "on tower: cd /w/repo && claude --resume a"
