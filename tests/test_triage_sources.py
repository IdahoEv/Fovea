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
    other["read_at"] = read_at
    other["workstreams"] = [w for w in other["workstreams"] if w["id"] == "ws-aaaaaaaaaaa2"]
    other["sessions"] = [
        s for s in other["sessions"] if s.get("workstream_id") == "ws-aaaaaaaaaaa2" or s["id"] == "claude-governor"
    ]
    other["running_checks"] = [{"session_id": "opencode-ses_login", "state": "running"}]
    return other


def build(*snapshots: dict[str, Any], **options: Any) -> list[view.Row]:
    options.setdefault("dir_exists", lambda path: True)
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
    login = next(r for r in stale if r.name == "Fix login redirect")
    assert login.alerts and "!" in login.tags

    text = triage.render_list(rows, NOW)
    tail = text.split("\nStale (2)\n", 1)[1].splitlines()
    assert tail and all(line.startswith("  ") and "[9b8a7c6d, read 10m ago]" in line for line in tail)


def test_a_recent_host_report_stays_in_the_main_list(snapshot: dict[str, Any]) -> None:
    rows = build(snapshot, remote(snapshot, "2026-12-11T11:59:30Z"))
    assert not any(r.stale for r in rows)
    assert {r.host for r in rows if r.name == "Fix login redirect"} == {"4f1c2a9e", "9b8a7c6d"}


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
