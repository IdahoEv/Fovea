"""GitHub merges seen on refresh, and finishes that cleanup blocks (UI design, Finishing)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from fovea import cli
from fovea.commands import pr_cache
from fovea.contracts import PrFacts, PrStatus
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record.schema import utc_now
from fovea.ui import triage

ENV = LifecycleEnv()
MERGED_AT = "2026-12-10T12:00:00Z"


@pytest.fixture
def ws_worktree(state_root: Path, repo: Path, tmp_path: Path) -> Path:
    wt = tmp_path / "Is7-add-widget"
    git(repo, "worktree", "add", "-q", "-b", "Is7-add-widget", str(wt))
    workstream_lc.create(wt, slug="add-widget", tickets=[], branch="Is7-add-widget", origin="ticket", env=ENV)
    return wt


def github_says(monkeypatch: pytest.MonkeyPatch, state: str, merged_at: str = "") -> None:
    def fetch(repo: str, number: int) -> PrStatus:
        return PrStatus(number=number, state=state, head="h1", checks="passing", approval="approved",
                        conflicts="clean", merged_at=merged_at)

    monkeypatch.setattr(pr_cache, "fetch_status", fetch)


def stub_finish_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    merged = PrFacts(number=35, state="merged", merged_at=MERGED_AT)
    monkeypatch.setattr("fovea.adapters.forge.github.find_pr", lambda repo, branch, **_: merged)
    monkeypatch.setattr("fovea.adapters.agent.claude.background_session_ids", lambda run=None: set())


def listed(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    capsys.readouterr()
    assert cli.main(["list", "--json"]) == 0
    return list(json.loads(capsys.readouterr().out)["entries"])


def finish(worktree: Path) -> int:
    return cli.main(["finish", "--tool", "claude", "--dir", str(worktree)])


def finish_alerts(worktree: Path) -> list[dict[str, Any]]:
    read = query.read_workstream(worktree)
    assert read is not None
    return [e for e in read.record.get("attention", []) if e.get("cause") == "finish-failed"]


def test_a_pr_merged_on_github_turns_the_entry_done_on_refresh(
    ws_worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_lc.record_pr(ws_worktree, number=35, state="open", env=ENV)
    merged_at = utc_now()
    github_says(monkeypatch, "merged", merged_at)

    [entry] = listed(capsys)

    assert entry["done"] is True and "DONE" in entry["tags"] and "!" not in entry["tags"]
    assert entry["group"] == 8
    read = query.read_workstream(ws_worktree)
    assert read is not None
    assert read.record["prs"][-1] == {"number": 35, "state": "merged", "merged_at": merged_at}


def test_a_pr_closed_unmerged_is_recorded_but_not_done(
    ws_worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_lc.record_pr(ws_worktree, number=35, state="open", env=ENV)
    github_says(monkeypatch, "closed")

    [entry] = listed(capsys)

    assert entry["done"] is False and "DONE" not in entry["tags"]
    read = query.read_workstream(ws_worktree)
    assert read is not None and read.record["prs"][-1]["state"] == "closed"


def test_done_rows_print_gray_only_in_color() -> None:
    from fovea.ui.view import Row

    row = Row(kind="workstream", glyph="●", agent="", name="add-widget", tags=("DONE",), status="none", group=8,
              done=True)
    assert triage.render_list([row], MERGED_AT, color=True).startswith(triage.GRAY)
    assert triage.GRAY not in triage.render_list([row], MERGED_AT)


def test_blocked_cleanup_keeps_a_done_entry_with_an_alert_naming_the_blocker(
    ws_worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_lc.record_pr(ws_worktree, number=35, state="open", env=ENV)
    stub_finish_lookup(monkeypatch)
    (ws_worktree / "notes.txt").write_text("keep me\n", encoding="utf-8")

    assert finish(ws_worktree) == 4

    assert "blocked: uncommitted or untracked files: notes.txt" in capsys.readouterr().out
    assert paths.workstream_path(ws_worktree).is_file()
    [alert] = finish_alerts(ws_worktree)
    assert alert["request"] == "Cleanup blocked: uncommitted or untracked files: notes.txt"
    [entry] = listed(capsys)
    assert entry["tags"][:2] == ["!", "DONE"] and entry["group"] == 2
    assert entry["alerts"][0]["request"] == alert["request"]


def test_the_same_blocker_keeps_one_alert_and_a_new_one_replaces_it(
    ws_worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_lc.record_pr(ws_worktree, number=35, state="open", env=ENV)
    stub_finish_lookup(monkeypatch)
    (ws_worktree / "notes.txt").write_text("x\n", encoding="utf-8")
    assert finish(ws_worktree) == 4
    assert finish(ws_worktree) == 4
    [first] = finish_alerts(ws_worktree)
    assert not first.get("cleared_at")

    for name in ("a.txt", "b.txt", "c.txt"):
        (ws_worktree / name).write_text("x\n", encoding="utf-8")
    assert finish(ws_worktree) == 4

    old, new = finish_alerts(ws_worktree)
    assert old["wait_id"] == first["wait_id"] and old.get("cleared_at")
    assert new["request"].endswith("a.txt, b.txt, c.txt (+1 more)") and not new.get("cleared_at")


def test_a_clean_retry_clears_the_alert_and_removes_the_entry(
    ws_worktree: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_lc.record_pr(ws_worktree, number=35, state="open", env=ENV)
    stub_finish_lookup(monkeypatch)
    blocker = ws_worktree / "notes.txt"
    blocker.write_text("x\n", encoding="utf-8")
    assert finish(ws_worktree) == 4
    blocker.unlink()

    assert finish(ws_worktree) == 0

    assert not paths.workstream_path(ws_worktree).exists()
    assert [(e["kind"], e["name"], e["alerts"]) for e in listed(capsys)] == [("worktree", "Is7-add-widget", [])]
    git(repo, "worktree", "remove", str(ws_worktree))
    assert listed(capsys) == []


def test_unreadable_worktree_status_blocks_with_an_alert(
    ws_worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_lc.record_pr(ws_worktree, number=35, state="open", env=ENV)
    stub_finish_lookup(monkeypatch)
    monkeypatch.setattr("fovea.adapters.worktree.git.changed_paths", lambda cwd: None)

    assert finish(ws_worktree) == 4

    [alert] = finish_alerts(ws_worktree)
    assert alert["request"] == "Cleanup blocked: git cannot read the worktree's status"
    assert paths.workstream_path(ws_worktree).is_file()
