"""Parking: the commands, muting, and each way a parked workstream returns."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from fovea import cli, hook
from fovea.adapters.tracker import TrackerError
from fovea.commands import blockers
from fovea.contracts import AgentSessionFacts, TicketFact
from fovea.lifecycle import attention
from fovea.lifecycle import finish as finish_lc
from fovea.lifecycle import park as park_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query, store
from fovea.ui import header, panel, triage

ENV = LifecycleEnv()
NOW = "2026-12-16T10:00:00Z"
LOCAL = "4f1c2a9e0b7d4c3e8a6f5b2d1c0e9f8a"


@pytest.fixture
def ws(state_root: Path, worktree: Path) -> dict[str, Any]:
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch=worktree.name,
        origin="ticket", env=ENV,
    )


def until(number: str) -> dict[str, str]:
    return {"provider": "github", "id": number, "repo": "acme/widget"}


def lead(worktree: Path, ws_id: str) -> str:
    session_lc.prepare_launch(
        worktree, tool="claude", workstream_id=ws_id, role="lead", purpose="implement", env=ENV
    )
    facts = AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree))
    return str(session_lc.start_from_pending(facts, env=ENV).record["id"])


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out + out.err


def record_of(worktree: Path) -> dict[str, Any]:
    read = query.read_workstream(worktree)
    assert read is not None
    return dict(read.record)


def issue(state: str) -> Any:
    def fetch(repo: str, number: str, **_: object) -> TicketFact:
        return TicketFact(provider="github", id=number, url="", title="", body="", state=state, labels=())

    return fetch


def prompt(sid: str, worktree: Path, text: str) -> None:
    payload = {"session_id": sid.removeprefix("claude-"), "cwd": str(worktree), "prompt": text}
    hook.dispatch("user-prompt-submit", payload, ENV, {})


def test_park_records_the_reason_and_unpark_removes_it(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = run(capsys, "park", ws["id"], "--reason", "after the other one")
    assert rc == 0, out
    assert record_of(worktree)["park"]["reason"] == "after the other one"

    rc, out = run(capsys, "unpark", ws["id"])
    assert rc == 0, out
    assert "park" not in record_of(worktree)


def test_the_reason_is_optional_and_only_workstreams_park(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = lead(worktree, ws["id"])
    rc, out = run(capsys, "park", sid)
    assert rc != 0 and "workstream" in out
    assert run(capsys, "park", ws["id"])[0] == 0
    assert "reason" not in record_of(worktree)["park"]


def test_until_records_an_open_github_issue_of_the_origin_repository(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def fetch(repo: str, number: str, **_: object) -> TicketFact:
        asked.append(repo)
        return issue("open")(repo, number)

    monkeypatch.setattr("fovea.adapters.tracker.github.fetch", fetch)
    rc, out = run(capsys, "park", ws["id"], "--until", "#240")
    assert rc == 0, out
    assert record_of(worktree)["park"]["until"] == until("240")
    assert asked == ["acme/widget"]


def test_until_refuses_a_checkout_with_no_origin_repository(
    ws: dict[str, Any], worktree: Path, repo: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git(repo, "remote", "remove", "origin")
    monkeypatch.setattr("fovea.adapters.tracker.github.fetch", issue("open"))
    rc, out = run(capsys, "park", ws["id"], "--until", "#240")
    assert rc != 0 and "origin" in out
    assert "park" not in record_of(worktree)


_real_run = subprocess.run


def hung(argv: list[str], **kwargs: Any) -> Any:
    """`gh` stalls; git still answers."""
    if argv[0] == "gh":
        raise subprocess.TimeoutExpired("gh", 60)
    return _real_run(argv, **kwargs)


@pytest.mark.parametrize(("state", "word"), [("closed", "closed"), (None, "cannot")])
def test_until_refuses_a_ticket_it_cannot_wait_on(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    state: str | None, word: str,
) -> None:
    def unreadable(*_: object, **__: object) -> TicketFact:
        raise TrackerError("offline")

    monkeypatch.setattr("fovea.adapters.tracker.github.fetch", issue(state) if state else unreadable)
    rc, out = run(capsys, "park", ws["id"], "--until", "#240")
    assert rc != 0 and word in out
    assert "park" not in record_of(worktree)


def test_until_refuses_a_tracker_that_reports_no_open_state(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (worktree / ".fovea").mkdir(exist_ok=True)
    (worktree / ".fovea" / "config.yaml").write_text("tracker:\n  provider: shortcut\n", encoding="utf-8")
    rc, out = run(capsys, "park", ws["id"], "--until", "#240")
    assert rc != 0 and "shortcut" in out


def test_a_users_prompt_unparks(ws: dict[str, Any], worktree: Path) -> None:
    sid = lead(worktree, ws["id"])
    park_lc.park(worktree, env=ENV)
    prompt(sid, worktree, "carry on")
    assert "park" not in record_of(worktree)


def test_a_background_task_notice_does_not_unpark(ws: dict[str, Any], worktree: Path) -> None:
    sid = lead(worktree, ws["id"])
    park_lc.park(worktree, env=ENV)
    prompt(sid, worktree, "<task-notification>\n<task-id>x</task-id>\n</task-notification>")
    assert "park" in record_of(worktree)


def test_agent_activity_does_not_unpark(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = lead(worktree, ws["id"])
    park_lc.park(worktree, env=ENV)
    rc, out = run(capsys, "phase", "WIP", "--session", sid, "--dir", str(worktree))
    assert rc == 0, out
    hook.dispatch("stop", {"session_id": "a", "cwd": str(worktree)}, ENV, {})
    assert "park" in record_of(worktree)


@pytest.mark.parametrize("done", ["closed", "merged"])
def test_a_closed_blocker_unparks_and_needs_you(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch, done: str
) -> None:
    park_lc.park(worktree, until=until("240"), env=ENV)
    monkeypatch.setattr("fovea.adapters.tracker.github.fetch", issue("open"))
    blockers.check(query.load_host(), now=NOW)
    assert "park" in record_of(worktree)

    monkeypatch.setattr("fovea.adapters.tracker.github.fetch", issue(done))
    blockers.check(query.load_host(), now="2026-12-16T10:05:00Z")

    record = record_of(worktree)
    assert "park" not in record
    [alert] = attention.open_entries(record)
    assert alert["cause"] == "blocker-closed" and "#240" in alert["request"]


def test_parking_again_answers_a_closed_blockers_alert(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    park_lc.park(worktree, until=until("240"), env=ENV)
    monkeypatch.setattr("fovea.adapters.tracker.github.fetch", issue("closed"))
    blockers.check(query.load_host(), now=NOW)

    park_lc.park(worktree, env=ENV)
    park_lc.unpark(worktree, env=ENV)

    assert attention.open_entries(record_of(worktree)) == []


def test_a_blocker_is_read_at_most_once_a_minute(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fetch(repo: str, number: str, **_: object) -> TicketFact:
        calls.append(number)
        return issue("open")(repo, number)

    monkeypatch.setattr("fovea.adapters.tracker.github.fetch", fetch)
    park_lc.park(worktree, until=until("240"), env=ENV)
    blockers.check(query.load_host(), now=NOW)
    blockers.check(query.load_host(), now="2026-12-16T10:00:30Z")
    assert calls == ["240"]


def test_workstreams_sharing_a_blocker_unpark_together(
    ws: dict[str, Any], worktree: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "Is8-other"
    git(repo, "worktree", "add", "-q", "-b", "Is8-other", str(other))
    workstream_lc.create(
        other, slug="other", tickets=[{"provider": "github", "id": "8"}], branch=other.name,
        origin="ticket", env=ENV,
    )
    for path in (worktree, other):
        park_lc.park(path, until=until("240"), env=ENV)
    monkeypatch.setattr("fovea.adapters.tracker.github.fetch", issue("closed"))

    blockers.check(query.load_host(), now=NOW)

    assert "park" not in record_of(worktree) and "park" not in record_of(other)


def test_a_hung_tracker_warns_and_leaves_the_park(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    park_lc.park(worktree, until=until("240"), env=ENV)
    monkeypatch.setattr("subprocess.run", hung)

    assert not blockers.check(query.load_host(), now=NOW)

    assert "not read" in capsys.readouterr().err and "park" in record_of(worktree)


def test_until_refuses_when_the_tracker_hangs(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("subprocess.run", hung)
    rc, out = run(capsys, "park", ws["id"], "--until", "#240")
    assert rc != 0 and "refused" in out


def test_an_agy_users_prompt_unparks(ws: dict[str, Any], worktree: Path) -> None:
    session_lc.prepare_launch(
        worktree, tool="agy", workstream_id=ws["id"], role="lead", purpose="implement", env=ENV
    )
    payload = {"conversationId": "c1", "workspacePaths": [str(worktree)]}
    hook.dispatch_agy("SessionStart", payload, ENV, {})
    park_lc.park(worktree, env=ENV)

    hook.dispatch_agy("PreInvocation", {**payload, "invocationNum": 0}, ENV, {})

    assert "park" not in record_of(worktree)


def test_this_machines_name_is_not_another_host(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("fovea.commands.host_name.local_name", lambda: "laptop")
    rc, out = run(capsys, "park", ws["id"], "--host", "laptop")
    assert rc == 0, out
    assert "park" in record_of(worktree)


def test_a_remote_workstream_is_left_to_its_own_host(
    state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = "9b8a7c6d5e4f43210123456789abcdef"
    store.write_cache_host(remote, {**parked_snapshot(), "host_id": remote})

    rc, out = run(capsys, "unpark", "ws-000000000001")

    assert rc == 3, out
    assert "Run it there: fovea unpark ws-000000000001" in out

    rc, out = run(capsys, "park", "ws-000000000001", "--reason", "after the API", "--until", "#5")

    assert rc == 3, out
    assert "Run it there: fovea park ws-000000000001 --reason 'after the API' --until '#5'" in out


def test_a_blocked_cleanup_is_not_hidden_by_parking(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    park_lc.park(worktree, env=ENV)
    finish_lc.hold(worktree, "uncommitted changes", env=ENV)

    rc, out = run(capsys, "list", "--no-refresh", "--width", "0")

    assert rc == 0 and "Parked" not in out and "uncommitted changes" in out


def test_the_panel_draws_a_parked_rows_reason_and_blocker(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    park_lc.park(worktree, reason="after the API", until=until("240"), env=ENV)

    assert cli.main(["panel", "--no-refresh"]) == 0

    found = json.loads(capsys.readouterr().out)
    [entry] = [e for section in found["sections"] for e in section["entries"] if e["parked"]]
    assert "after the API" in entry["detail"] and "#240" in entry["detail"]


def test_show_says_a_workstream_is_parked(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    park_lc.park(worktree, reason="after the API", until=until("240"), env=ENV)

    rc, out = run(capsys, "show", ws["id"])

    assert rc == 0 and "parked: after the API; until #240" in out


def test_a_workstream_owing_cleanup_refuses_park_and_keeps_its_blocker(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    park_lc.park(worktree, reason="after the API", until=until("240"), env=ENV)
    stored = record_of(worktree)["park"]
    finish_lc.hold(worktree, "uncommitted changes", env=ENV)

    rc, out = run(capsys, "park", ws["id"])

    assert rc != 0 and "cleanup" in out and "parked:" not in out
    assert record_of(worktree)["park"] == stored


def parked_snapshot() -> dict[str, Any]:
    question = [{"wait_id": "w1", "cause": "question", "request": "Which DB?", "since": NOW}]
    session = {"schema_version": 0, "id": "claude-a", "tool": "claude", "native_id": "a", "state": "open",
               "cwd": "/w/repo", "repo": "acme/widget", "started_at": NOW, "updated_at": NOW,
               "workstream_id": "ws-000000000001", "role": "lead", "attention": question}
    record = {"schema_version": 0, "id": "ws-000000000001", "slug": "add-widget", "stage": "wip",
              "attention": question,
              "park": {"since": NOW, "reason": "after the API", "until": {"provider": "github", "id": "240"}}}
    return {"schema_version": 0, "host_id": LOCAL, "read_at": NOW, "sessions": [session],
            "running_checks": [{"session_id": "claude-a", "state": "running"}],
            "workstreams": [{"id": "ws-000000000001", "path": "/w/repo", "status": "ok", "reason": "",
                             "record": record}]}


def parked_rows() -> list[Any]:
    return triage.build([parked_snapshot()], now=NOW, dir_exists=lambda _: True, local_host=LOCAL)


def test_a_parked_row_raises_no_alert_anywhere() -> None:
    [row] = parked_rows()
    assert row.parked and not row.alerts and "!" not in row.tags
    assert header.model(parked_rows(), NOW, local_host=LOCAL) == header.model([], NOW, local_host=LOCAL)


def test_the_list_collapses_parked_rows_until_asked() -> None:
    closed = triage.render_list(parked_rows(), NOW)
    assert "Parked (1)" in closed and "add-widget" not in closed

    shown = triage.render_list(parked_rows(), NOW, show_parked=True)
    assert "add-widget" in shown and "after the API" in shown and "#240" in shown


def test_the_panel_puts_parked_rows_in_their_own_last_section() -> None:
    found = panel.model(parked_rows(), NOW, local_host=LOCAL)
    [section] = found["sections"]
    assert (section["title"], section["parked"]) == ("Parked", True)
    [entry] = section["entries"]
    assert entry["parked"] and not entry["needs_you"]
    assert "after the API" in entry["outcome"] and "#240" in entry["outcome"]
    assert json.dumps(found)
