"""Triage List sources: unrecorded worktrees, cached host snapshots, the stale section and the urgency order."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from conftest import git, make_repo
from fovea import cli
from fovea.record import paths, query, store
from fovea.ui import triage, view

FIXTURES = Path(__file__).parent / "fixtures" / "triage"
NOW = "2026-12-11T12:00:00Z"
LOCAL = "4f1c2a9e0b7d4c3e8a6f5b2d1c0e9f8a"
REMOTE = "9b8a7c6d5e4f30211203f4e5d6c7b8a9"


@pytest.fixture
def snapshot() -> dict[str, Any]:
    return dict(json.loads((FIXTURES / "local.json").read_text(encoding="utf-8")))


def remote(snapshot: dict[str, Any], read_at: str) -> dict[str, Any]:
    other = copy.deepcopy(snapshot)
    other["host_id"] = REMOTE
    other["machine"] = "tower"
    other["read_at"] = read_at
    other["workstreams"] = [w for w in other["workstreams"] if w["id"] == "ws-aaaaaaaaaaa2"]
    other["sessions"] = [
        s for s in other["sessions"] if s.get("workstream_id") == "ws-aaaaaaaaaaa2" or s["id"] == "claude-governor"
    ]
    other["running_checks"] = [{"session_id": "opencode-ses_login", "state": "running"}]
    return other


def build(*snapshots: dict[str, Any], **options: Any) -> list[view.Row]:
    options.setdefault("dir_exists", lambda path: True)
    options.setdefault("local_host", LOCAL)
    return triage.build(list(snapshots), now=NOW, **options)


@pytest.mark.parametrize(
    ("causes", "ready", "status", "group"),
    [
        (["question"], False, "idle", 1),
        (["permission", "auth"], False, "working", 1),
        (["finish-failed"], False, "working", 2),
        (["auth"], True, "idle", 2),
        ([], True, "unknown", 3),
        ([], False, "waiting", 5),
        ([], False, "working", 6),
        ([], False, "idle", 7),
        ([], False, "unknown", 8),
        ([], False, "ended", 8),
        ([], False, "none", 8),
    ],
)
def test_urgency_group_table(causes: list[str], ready: bool, status: str, group: int) -> None:
    alerts = [view.Alert(f"w{i}", cause, "", f"2026-12-11T1{i}:00:00Z", "session") for i, cause in enumerate(causes)]
    assert view.urgency_group(alerts, ready, status) == (group, alerts[0].since if alerts else "")


def test_worktree_without_a_record_is_listed_with_its_unlinked_sessions(snapshot: dict[str, Any]) -> None:
    snapshot["unlinked_worktrees"] = [
        {"path": "/work/Is30-forgotten", "branch": "Is30-forgotten", "repo": "/work/.git", "project": "acme/widget"}
    ]
    snapshot["sessions"].append(
        {"id": "claude-stray", "tool": "claude", "state": "open", "cwd": "/work/Is30-forgotten/src", "goal": "Stray fix"}
    )

    rows = build(snapshot)

    worktree = next(r for r in rows if r.kind == "worktree")
    assert (worktree.glyph, worktree.name, worktree.project, worktree.path) == (
        "○", "Is30-forgotten", "acme/widget", "/work/Is30-forgotten"
    )
    assert (worktree.status, worktree.group, worktree.agent) == ("none", view.LATE_GROUP, "")
    assert worktree.note == "unlinked session here: Stray fix"
    assert any(r.session_id == "claude-stray" and r.kind == "standalone" for r in rows)


def test_a_worktree_with_no_sessions_has_no_note(snapshot: dict[str, Any]) -> None:
    snapshot["unlinked_worktrees"] = [{"path": "/elsewhere/Is31-x", "branch": "Is31-x", "project": "acme/widget"}]
    assert next(r for r in build(snapshot) if r.kind == "worktree").note == ""


def test_an_old_host_report_moves_to_the_stale_section_with_its_read_time(snapshot: dict[str, Any]) -> None:
    rows = build(snapshot, remote(snapshot, "2026-12-11T11:50:00Z"))

    stale = [r for r in rows if r.stale]
    assert {r.host for r in stale} == {"9b8a7c6d"}
    assert {r.read_at for r in stale} == {"2026-12-11T11:50:00Z"}
    assert rows[-len(stale):] == stale
    login = next(r for r in stale if r.name == "fix login redirect")
    assert login.alerts and "!" in login.tags

    text = triage.render_list(rows, NOW)
    tail = text.split("\nStale (2)\n", 1)[1].splitlines()
    assert tail and all(line.startswith("  ") and "[tower, read 10m ago]" in line for line in tail)


def test_stale_entries_supply_no_current_status_or_readiness(snapshot: dict[str, Any]) -> None:
    prs = json.loads((FIXTURES / "local-prs.json").read_text(encoding="utf-8"))
    old = copy.deepcopy(snapshot)
    old["read_at"] = "2026-12-11T11:50:00Z"
    current = build(snapshot, prs=prs)
    assert any(r.ready_to_merge for r in current)

    rows = build(old, prs=prs)

    every = [r for row in rows for r in (row, *row.helpers)]
    assert not {r.status for r in every} & {"working", "waiting", "idle", "ended"}
    assert not any(r.ready_to_merge or r.waiting_on_teammate or r.remaining or r.status_since for r in every)
    assert not any("!" in r.tags and not r.alerts for r in every)
    assert not any(r.agent and not r.agent.endswith("?") for r in every)
    assert "ready to merge" not in triage.render_list(rows, NOW)
    login = next(r for r in rows if r.name == "fix login redirect")
    assert login.last_activity == "last seen working" and login.alerts


def test_a_failed_collection_is_stale_however_recent_the_data(snapshot: dict[str, Any]) -> None:
    other = remote(snapshot, "2026-12-11T11:59:30Z")
    other["collect_error"] = "hc timed out"
    rows = build(snapshot, other)
    assert {r.host for r in rows if r.stale} == {"9b8a7c6d"}


def test_a_recent_host_report_stays_in_the_main_list(snapshot: dict[str, Any]) -> None:
    rows = build(snapshot, remote(snapshot, "2026-12-11T11:59:30Z"))
    assert not any(r.stale for r in rows)
    assert {r.host for r in rows if r.name == "fix login redirect"} == {"4f1c2a9e", "9b8a7c6d"}


@pytest.mark.parametrize(
    ("version", "why"),
    [(99, "snapshot format v99 is newer than this fovea reads"), (None, "snapshot unreadable")],
)
def test_an_unreadable_host_file_is_one_unknown_stale_entry(
    snapshot: dict[str, Any], version: int | None, why: str
) -> None:
    newer = remote(snapshot, NOW)
    newer["schema_version"] = version

    rows = [r for r in build(snapshot, newer) if r.host == "9b8a7c6d"]

    assert len(rows) == 1
    host = rows[0]
    assert (host.kind, host.status, host.stale, host.last_activity) == ("host", "unknown", True, why)
    assert host.read_at == NOW


def test_the_newest_report_of_a_host_replaces_older_copies(snapshot: dict[str, Any]) -> None:
    cached = copy.deepcopy(snapshot)
    cached["read_at"] = "2026-12-11T09:00:00Z"
    rows = build(cached, snapshot)
    assert not any(r.stale for r in rows)
    assert len(rows) == len(build(snapshot))


def test_only_local_sessions_are_hidden_for_a_missing_directory(snapshot: dict[str, Any]) -> None:
    rows = build(snapshot, remote(snapshot, NOW), dir_exists=lambda path: False, local_host=LOCAL)
    governors = [r.host for r in rows if r.session_id == "claude-governor"]
    assert governors == ["9b8a7c6d"]


def test_cached_host_files_are_read_including_unreadable_ones(state_root: Path) -> None:
    store.write_cache_host("h1", {"schema_version": 0, "host_id": "h1"})
    bad = paths.cache_host_path("h2")
    bad.write_text("{not json", encoding="utf-8")

    assert [(h["host_id"], h.get("schema_version")) for h in query.list_cache_hosts()] == [("h1", 0), ("h2", None)]


def test_list_shows_unrecorded_worktrees_and_stale_cached_hosts(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    snapshot: dict[str, Any],
) -> None:
    repo = make_repo(tmp_path / "repo")
    forgotten = tmp_path / "Is8-forgotten"
    git(repo, "worktree", "add", "-q", "-b", "Is8-forgotten", str(forgotten))
    store.write_cache_host(REMOTE, remote(snapshot, "2020-01-01T00:00:00Z"))
    monkeypatch.chdir(repo)

    assert cli.main(["list", "--no-refresh", "--json"]) == 0

    entries = json.loads(capsys.readouterr().out)["entries"]
    worktree = next(e for e in entries if e["kind"] == "worktree")
    assert (worktree["name"], worktree["project"], worktree["stale"]) == ("Is8-forgotten", "acme/widget", False)
    assert {e["host"] for e in entries if e["stale"]} == {"9b8a7c6d"}


def test_list_filters_and_groups_cached_hosts_at_a_narrow_width(
    state_root: Path, capsys: pytest.CaptureFixture[str], snapshot: dict[str, Any]
) -> None:
    store.write_cache_host(REMOTE, remote(snapshot, "2020-01-01T00:00:00Z"))

    assert cli.main(["list", "--no-refresh", "--host", "9b8a", "--group-by", "project", "--width", "50"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Stale (2)"
    assert all(len(line) <= 50 for line in lines)

    assert cli.main(["list", "--no-refresh", "--host", "9b8a", "--json"]) == 0
    entries = json.loads(capsys.readouterr().out)["entries"]
    assert entries and {(e["host"], e["stale"]) for e in entries} == {("9b8a7c6d", True)}

    assert cli.main(["list", "--no-refresh", "--project", "acme/nothing"]) == 0
    assert capsys.readouterr().out.strip() == "No open workstreams, worktrees or sessions."


def test_cached_host_workstream_keeps_the_project_its_snapshot_carries(snapshot: dict[str, Any]) -> None:
    other = remote(snapshot, NOW)
    other["sessions"] = []
    other["projects"] = {"ws-aaaaaaaaaaa2": "acme/remote"}
    rows = [r for r in build(snapshot, other) if r.workstream_id == "ws-aaaaaaaaaaa2" and r.host == "9b8a7c6d"]
    assert rows and {r.project for r in rows} == {"acme/remote"}
    assert triage.filter_rows(rows, project="acme/remote") == rows


def test_received_records_of_a_newer_format_are_unreadable(snapshot: dict[str, Any]) -> None:
    other = remote(snapshot, NOW)
    other["workstreams"][0]["record"]["schema_version"] = 99
    login = next(s for s in other["sessions"] if s["id"] == "opencode-ses_login")
    login["schema_version"] = 99

    rows = [r for r in build(other)]

    workstream = next(r for r in rows if r.kind == "workstream")
    assert (workstream.status, workstream.last_activity) == ("unreadable", "schema_version_unsupported")
    session = next(r for r in (workstream, *workstream.helpers) if r.kind == "helper" and not r.alerts)
    assert session.status == "unknown"


def test_local_records_of_a_newer_format_are_unreadable(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "wt"
    folder.mkdir()
    (folder / ".workstream.json").write_text('{"schema_version": 99, "id": "ws-bbbbbbbbbbbb"}', encoding="utf-8")
    index = paths.index_path("ws-bbbbbbbbbbbb")
    index.parent.mkdir(parents=True)
    index.write_text(json.dumps({"schema_version": 0, "id": "ws-bbbbbbbbbbbb", "path": str(folder)}), encoding="utf-8")
    paths.sessions_dir().mkdir(parents=True)
    paths.session_path("claude-new").write_text(
        json.dumps({"schema_version": 99, "id": "claude-new", "tool": "claude", "state": "open", "summary": "secret"}),
        encoding="utf-8",
    )

    assert cli.main(["snapshot", "--host-json"]) == 0

    out = json.loads(capsys.readouterr().out)
    assert [(w["status"], w["reason"]) for w in out["workstreams"]] == [("unreadable", "schema_version_unsupported")]
    assert [(s["id"], "summary" in s) for s in out["sessions"]] == [("claude-new", False)]
    assert out["running_checks"] == [{"session_id": "claude-new", "state": "unknown"}]
