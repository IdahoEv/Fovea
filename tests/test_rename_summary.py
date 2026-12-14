"""`fovea rename` and `fovea summary`: what they change, and the default summary at workstream creation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from fovea import cli
from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.telemetry.emitter import Emitter

ENV = LifecycleEnv()


def ticket(n: str, title: str = "Add the widget") -> dict[str, str]:
    return {"provider": "github", "id": n, "title": title}


def make_ws(wt: Path, *tickets: dict[str, str], **kwargs: Any) -> dict[str, Any]:
    return workstream_lc.create(
        wt, slug="add widget", tickets=list(tickets) or [ticket("7")], branch=wt.name, origin="ticket",
        env=ENV, title="Add the widget", **kwargs,
    )


def record_of(wt: Path) -> dict[str, Any]:
    read = query.read_workstream(wt)
    assert read is not None
    return read.record


def session(wt: Path, native: str, ws_id: str = "", role: str = "lead") -> str:
    if ws_id:
        session_lc.prepare_launch(wt, tool="claude", workstream_id=ws_id, role=role, purpose="implement", env=ENV)
        result = session_lc.start_from_pending(AgentSessionFacts(tool="claude", native_id=native, cwd=str(wt)), env=ENV)
    else:
        result = session_lc.start(AgentSessionFacts(tool="claude", native_id=native, cwd=str(wt)), env=ENV)
    return str(result.record["id"])


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out + out.err


def test_rename_changes_the_displayed_name_not_the_branch_or_folder(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = make_ws(worktree)
    rc, out = run(capsys, "rename", ws["id"], "  outside   workflow research ")
    assert rc == 0, out
    assert record_of(worktree)["slug"] == "outside workflow research"
    assert record_of(worktree)["branch"] == worktree.name
    assert git(worktree, "branch", "--show-current") == worktree.name
    assert worktree.is_dir()
    rc, out = run(capsys, "list", "--no-refresh")
    line = next(line for line in out.splitlines() if "outside workflow research" in line)
    assert "Is7" in line  # ticket column and renamed goal on the same list row


@pytest.mark.parametrize("slug", ["", "   "])
def test_rename_rejects_an_empty_name(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], slug: str
) -> None:
    ws = make_ws(worktree)
    rc, _ = run(capsys, "rename", ws["id"], slug)
    assert rc == 1
    assert record_of(worktree)["slug"] == "add widget"


@pytest.mark.parametrize(
    ("tickets", "expected"),
    [
        ([ticket("7")], "Add the widget"),
        ([ticket("7", "x" * 80)], "x" * 80),
        ([ticket("7", "x" * 81)], ""),
        ([ticket("7", "")], ""),
        ([ticket("7"), ticket("8")], ""),
    ],
    ids=["one-ticket", "at-limit", "too-long", "no-title", "chain"],
)
def test_default_summary_is_the_single_fitting_ticket_title(
    state_root: Path, worktree: Path, tickets: list[dict[str, str]], expected: str
) -> None:
    record = make_ws(worktree, *tickets)
    assert record.get("summary", "") == expected
    assert record.get("summary_source", "") == ("ticket" if expected else "")


def test_an_explicit_summary_beats_the_default(state_root: Path, worktree: Path) -> None:
    record = make_ws(worktree, summary="Written by an agent")
    assert (record["summary"], record["summary_source"]) == ("Written by an agent", "agent")


def test_summary_command_records_the_users_text(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = make_ws(worktree)
    rc, out = run(capsys, "summary", ws["id"], "Make widgets\nfaster")
    assert rc == 0, out
    assert (record_of(worktree)["summary"], record_of(worktree)["summary_source"]) == ("Make widgets faster", "user")


@pytest.mark.parametrize("source", ["agent", "ticket"])
def test_nothing_automatic_overwrites_a_user_summary(state_root: Path, worktree: Path, source: str) -> None:
    make_ws(worktree)
    workstream_lc.set_summary(worktree, "mine", source="user", env=ENV)
    assert workstream_lc.set_summary(worktree, "theirs", source=source, env=ENV) is None
    workstream_lc.update_description(worktree, {"summary": "theirs", "summary_source": source}, env=ENV)
    assert (record_of(worktree)["summary"], record_of(worktree)["summary_source"]) == ("mine", "user")


def test_an_automatic_summary_replaces_an_automatic_one(state_root: Path, worktree: Path) -> None:
    make_ws(worktree)
    workstream_lc.set_summary(worktree, "better", source="agent", env=ENV)
    assert record_of(worktree)["summary"] == "better"


def test_user_replaces_own_summary(state_root: Path, worktree: Path) -> None:
    make_ws(worktree)
    workstream_lc.set_summary(worktree, "one", source="user", env=ENV)
    workstream_lc.set_summary(worktree, "two", source="user", env=ENV)
    assert record_of(worktree)["summary"] == "two"


def test_a_legacy_rewrite_keeps_the_user_summary(state_root: Path, worktree: Path) -> None:
    make_ws(worktree)
    workstream_lc.set_summary(worktree, "mine", source="user", env=ENV)
    (worktree / ".workstream.json").write_text('{"tags": ["WIP"], "tickets": [{"id": "7"}]}', encoding="utf-8")
    assert record_of(worktree)["summary"] == "mine"


def test_lead_session_summary_goes_to_the_workstream(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = make_ws(worktree)
    lead = session(worktree, "a", ws["id"])
    rc, out = run(capsys, "summary", lead, "from the lead")
    assert rc == 0, out
    assert record_of(worktree)["summary"] == "from the lead"


@pytest.mark.parametrize("role", ["helper", ""])
def test_other_sessions_have_their_own_summary(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], role: str
) -> None:
    ws = make_ws(worktree)
    sid = session(worktree, "b", ws["id"] if role else "", role)
    rc, out = run(capsys, "summary", sid, "mine")
    assert rc == 0, out
    record = query.read_session(sid)
    assert record is not None
    assert (record["summary"], record["summary_source"]) == ("mine", "user")
    assert record_of(worktree)["summary"] == "Add the widget"
    assert session_lc.set_summary(sid, "theirs", source="agent", env=ENV) is None


def test_rename_refuses_a_session_without_a_workstream(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = session(worktree, "c")
    rc, out = run(capsys, "rename", sid, "nope")
    assert rc == 1
    assert "not part of a workstream" in out


def test_unknown_target_fails(state_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "summary", "ws-000000000000", "text")
    assert rc == 1
    assert "no workstream or session" in out


def test_an_agent_running_the_summary_command_keeps_the_users_text(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = make_ws(worktree)
    run(capsys, "summary", ws["id"], "mine")
    rc, out = run(capsys, "summary", ws["id"], "theirs", "--source", "agent")
    assert rc == 0, out
    assert "kept the user's summary" in out
    assert (record_of(worktree)["summary"], record_of(worktree)["summary_source"]) == ("mine", "user")


def test_a_summary_edit_is_logged_and_a_refused_one_is_not(state_root: Path, worktree: Path) -> None:
    make_ws(worktree)
    env = LifecycleEnv(emitter=Emitter(JsonlSink(paths.telemetry_dir(state_root)), pool="work"))
    workstream_lc.set_summary(worktree, "mine", source="user", env=env)
    workstream_lc.set_summary(worktree, "theirs", source="agent", env=env)
    events = [
        json.loads(line)
        for file in paths.telemetry_log_dir(state_root).glob("*.jsonl")
        for line in file.read_text(encoding="utf-8").splitlines()
    ]
    assert [e["type"] for e in events] == ["workstream.updated"]
