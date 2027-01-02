"""Tests for `fovea promote` (talk promotion into a workstream in place)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.adapters.tracker import github
from fovea.commands import launch as cmd_launch
from fovea.commands import promote as cmd_promote
from fovea.contracts import AgentSessionFacts, TicketFact
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.telemetry.emitter import Emitter


class _RecordingSink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def append(self, event: dict[str, Any]) -> dict[str, Any]:
        self.events.append(event)
        return event


def _record_events(state_root: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sink = _RecordingSink()
    env = LifecycleEnv(emitter=Emitter(sink), state_root=state_root)
    monkeypatch.setattr(cmd_promote.runtime, "lifecycle_env", lambda _cwd: env)
    return sink.events


def _seed_talk_session(state_root: Path, repo: Path, session_id: str = "claude-talk-1") -> dict[str, object]:
    tool, native_id = session_lc.split_session_id(session_id)
    env = LifecycleEnv(state_root=state_root)
    result = session_lc.start(
        AgentSessionFacts(tool=tool, native_id=native_id, cwd=str(repo.resolve())),
        env=env,
        declaration={"purpose": "talk", "purpose_source": "launcher"},
    )
    return result.record


def _ticket(number: str, title: str, body: str = "") -> TicketFact:
    return TicketFact(
        provider="github",
        id=number,
        url=f"https://github.example/acme/widget/issues/{number}",
        title=title,
        body=body,
    )


def _field(out: str, key: str) -> str:
    prefix = f"{key}="
    return next(line.split("=", 1)[1] for line in out.splitlines() if line.startswith(prefix))


def test_promote_without_ticket_creates_talk_workstream_and_updates_session_in_place(
    state_root: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session_id = "claude-talk-1"
    before = _seed_talk_session(state_root, repo, session_id)
    events = _record_events(state_root, monkeypatch)
    launched: list[object] = []
    monkeypatch.setattr(cmd_launch, "launch_session", lambda **kw: launched.append(kw))

    rc = cli.main(["promote", "--slug", "event bus design", "--session", session_id, "--dir", str(repo)])
    out = capsys.readouterr().out

    assert rc == 0, out
    assert launched == []
    worktree = Path(_field(out, "worktree"))
    branch = _field(out, "branch")
    workstream_id = _field(out, "workstream")
    assert _field(out, "origin") == "talk"
    assert worktree.is_dir()
    assert branch == "event-bus-design"
    assert worktree.name == "event-bus-design"
    assert f"--dir {worktree} --session {session_id}" in out

    ws = query.read_workstream(worktree, root=state_root)
    assert ws is not None
    assert ws.record["id"] == workstream_id
    assert ws.record["slug"] == "event bus design"
    assert ws.record["tickets"] == []
    assert ws.record["branch"] == branch
    assert ws.record["stage"] == "plan"

    sessions = query.list_sessions(state_root)
    assert [s["id"] for s in sessions] == [session_id]
    after = sessions[0]
    assert after["workstream_id"] == workstream_id
    assert after["role"] == "lead"
    assert after["purpose"] == "implement"
    assert after["purpose_source"] == "user"
    assert after["cwd"] == before["cwd"]

    created = [e for e in events if e.get("type") == "workstream.created"]
    linked = [e for e in events if e.get("type") == "session.linked"]
    assert created and created[-1]["origin"] == "talk"
    assert created[-1]["from_session_id"] == session_id
    assert linked and linked[-1]["reason"] == "promoted"
    assert linked[-1]["role"] == "lead"


def test_promote_with_ticket_chain_matches_start_naming_and_marks_in_progress(
    state_root: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session_id = "opencode-talk-2"
    before = _seed_talk_session(state_root, repo, session_id)
    events = _record_events(state_root, monkeypatch)
    tickets = [
        _ticket("10", "Head ticket", "Fovea Workstream Slug: head chosen slug\n"),
        _ticket("11", "Later ticket"),
    ]
    by_id = {t.id: t for t in tickets}
    marked: list[tuple[str, str]] = []
    launched: list[object] = []
    monkeypatch.setattr(github, "fetch", lambda repo, number, cwd=None: by_id[number])
    monkeypatch.setattr(
        github, "mark_in_progress", lambda repo, number, branch, state="", cwd=None: marked.append((number, branch))
    )
    monkeypatch.setattr(cmd_launch, "launch_session", lambda **kw: launched.append(kw))

    rc = cli.main(["promote", "10,11", "--session", session_id, "--dir", str(repo)])
    out = capsys.readouterr().out

    assert rc == 0, out
    assert launched == []
    worktree = Path(_field(out, "worktree"))
    branch = _field(out, "branch")
    workstream_id = _field(out, "workstream")
    assert _field(out, "origin") == "ticket"
    assert branch == "Is10+11-head-chosen-slug"
    assert worktree.name == "Is10+11-head-chosen-slug"
    assert marked == [("10", branch), ("11", branch)]

    ws = query.read_workstream(worktree, root=state_root)
    assert ws is not None
    assert ws.record["stage"] == "plan"
    assert [t["id"] for t in ws.record["tickets"]] == ["10", "11"]

    after = query.read_session(session_id, state_root)
    assert after is not None
    assert after["workstream_id"] == workstream_id
    assert after["role"] == "lead"
    assert after["purpose"] == "implement"
    assert after["purpose_source"] == "user"
    assert after["cwd"] == before["cwd"]

    created = [e for e in events if e.get("type") == "workstream.created"]
    linked = [e for e in events if e.get("type") == "session.linked"]
    assert created and created[-1]["origin"] == "ticket"
    assert linked and linked[-1]["reason"] == "promoted"


def test_promote_without_ticket_requires_slug(
    state_root: Path,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session_id = "claude-talk-3"
    _seed_talk_session(state_root, repo, session_id)

    rc = cli.main(["promote", "--session", session_id, "--dir", str(repo)])
    err = capsys.readouterr().err

    assert rc != 0
    assert "--slug" in err


def test_promote_refuses_already_linked_session(
    state_root: Path,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session_id = "claude-talk-4"
    _seed_talk_session(state_root, repo, session_id)
    env = LifecycleEnv(state_root=state_root)
    session_lc.link(session_id, "ws-0123456789ab", "lead", reason="declared", env=env)

    rc = cli.main(["promote", "--slug", "another topic", "--session", session_id, "--dir", str(repo)])
    err = capsys.readouterr().err

    assert rc != 0
    assert "already linked" in err


def test_promote_refuses_malformed_session_id(
    state_root: Path,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["promote", "--slug", "bad session", "--session", "malformed", "--dir", str(repo)])
    err = capsys.readouterr().err

    assert rc != 0
    assert "error:" in err


def test_promote_refuses_existing_branch_worktree(
    state_root: Path,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = "claude-talk-5"
    second = "claude-talk-6"
    _seed_talk_session(state_root, repo, first)
    _seed_talk_session(state_root, repo, second)

    rc1 = cli.main(["promote", "--slug", "shared topic", "--session", first, "--dir", str(repo)])
    assert rc1 == 0, capsys.readouterr().out
    capsys.readouterr()

    rc2 = cli.main(["promote", "--slug", "shared topic", "--session", second, "--dir", str(repo)])
    err = capsys.readouterr().err

    assert rc2 != 0
    assert "already has a worktree" in err
    first_rec = query.read_session(first, state_root)
    second_rec = query.read_session(second, state_root)
    assert first_rec is not None and first_rec["role"] == "lead"
    assert second_rec is not None and "workstream_id" not in second_rec


@pytest.mark.parametrize(
    ("extra", "slug"),
    [
        ([], "diagnose unswitchable fovea pane rows"),
        (["--slug", "my own name"], "my own name"),
    ],
)
def test_promote_names_the_workstream_from_the_topic(
    extra: list[str], slug: str, state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed_talk_session(state_root, repo)
    session_lc.set_goal(
        "claude-talk-1", "diagnose the unswitchable fovea pane rows", source="user",
        env=LifecycleEnv(state_root=state_root),
    )
    _record_events(state_root, monkeypatch)

    rc = cli.main(["promote", *extra, "--session", "claude-talk-1", "--dir", str(repo)])
    out = capsys.readouterr().out

    assert rc == 0, out
    ws = query.read_workstream(Path(_field(out, "worktree")), root=state_root)
    assert ws is not None and ws.record["slug"] == slug


def test_promote_with_a_ticket_prefers_the_topic_to_the_ticket_slug(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _seed_talk_session(state_root, repo)
    session_lc.set_goal("claude-talk-1", "pane row names", source="user", env=LifecycleEnv(state_root=state_root))
    _record_events(state_root, monkeypatch)
    ticket = _ticket("12", "Something else entirely", "Fovea Workstream Slug: ticket line")
    monkeypatch.setattr(github, "fetch", lambda *_a, **_kw: ticket)
    monkeypatch.setattr(github, "mark_in_progress", lambda *_a, **_kw: None)

    rc = cli.main(["promote", "12", "--session", "claude-talk-1", "--dir", str(repo)])
    out = capsys.readouterr().out

    assert rc == 0, out
    ws = query.read_workstream(Path(_field(out, "worktree")), root=state_root)
    assert ws is not None and ws.record["slug"] == "pane row names"
