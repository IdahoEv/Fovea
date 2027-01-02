"""`fovea remove`: hide, dismiss, drop, finish, forget and remote commands, planned as data."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from conftest import git, stub_landing
from fovea import cli
from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git as git_adapter
from fovea.contracts import AgentSessionFacts, PrFacts
from fovea.lifecycle import projects
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query, store

ENV = LifecycleEnv()
BRANCH = "Is7-add-widget"
REMOTE = "9b8a7c6d5e4f30211203f4e5d6c7b8a9"


def run_cli(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out, out.err


def plan(capsys: pytest.CaptureFixture[str], *args: str) -> dict[str, Any]:
    rc, out, err = run_cli(capsys, "remove", *args, "--plan")
    assert rc == 0, err
    return json.loads(out)


def actions(found: dict[str, Any]) -> list[str]:
    return [c["action"] for c in found["choices"]]


def choice(found: dict[str, Any], action: str) -> dict[str, Any]:
    return next(c for c in found["choices"] if c["action"] == action)


@pytest.fixture
def states(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values: dict[str, str] = {}

    def fake(caller: str = "", *_: Any, **__: Any) -> Any:
        return lambda rec: values.get(str(rec.get("id")), "unknown")

    monkeypatch.setattr("fovea.commands.runtime.running_check", fake)
    return values


@pytest.fixture
def no_github(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forge, "find_pr", lambda repo, branch, **_: None)
    monkeypatch.setattr(git_adapter, "remote_branch_present", lambda cwd, branch, remote="origin": False)


def add_session(repo: Path, native: str, *, activity: str = "idle") -> str:
    result = session_lc.start(AgentSessionFacts(tool="claude", native_id=native, cwd=str(repo)), env=ENV)
    sid = str(result.record["id"])
    session_lc.set_activity(sid, activity, env=ENV)
    return sid


def make_worktree(repo: Path, tmp_path: Path, branch: str = BRANCH) -> Path:
    wt = tmp_path / branch
    git(repo, "worktree", "add", "-q", "-b", branch, str(wt))
    return wt


def make_ws(wt: Path, branch: str = BRANCH) -> dict[str, Any]:
    return workstream_lc.create(
        wt, slug="add widget", tickets=[{"provider": "github", "id": "7", "title": "Add widget"}],
        branch=branch, origin="ticket", env=ENV,
    )


def panel_entries(capsys: pytest.CaptureFixture[str], *extra: str) -> list[dict[str, Any]]:
    rc, out, err = run_cli(capsys, "panel", "--no-refresh", *extra)
    assert rc == 0, err
    found = json.loads(out)
    return [e for s in found["sections"] for e in s["entries"]]


def test_a_session_plans_dismiss_first_and_names_whether_it_may_be_running(
    repo: Path, tmp_path: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    sid = add_session(repo, "a")
    states[sid] = "running"

    running = plan(capsys, sid)
    states[sid] = "unknown"
    unknown = plan(capsys, sid)

    assert running["default"] == "dismiss" and actions(running) == ["dismiss", "hide"]
    assert running["local"] is True and running["kind"] == "standalone"
    assert "may still be running" in choice(running, "dismiss")["warnings"][0]
    assert "may still be running" in choice(unknown, "dismiss")["warnings"][0]
    assert "deletes nothing" in choice(running, "hide")["summary"]

    wt = make_worktree(repo, tmp_path)
    ws = make_ws(wt)
    lead = session_lc.start(AgentSessionFacts(tool="claude", native_id="lead", cwd=str(wt)), env=ENV).record
    session_lc.link(str(lead["id"]), str(ws["id"]), "lead", reason="created", env=ENV)
    helper = session_lc.start(AgentSessionFacts(tool="claude", native_id="h", cwd=str(wt)), env=ENV).record
    session_lc.link(str(helper["id"]), str(ws["id"]), "helper", reason="created", env=ENV)
    states[str(lead["id"])] = "not_running"
    states[str(helper["id"])] = "not_running"
    ended = plan(capsys, str(helper["id"]))

    assert choice(ended, "dismiss")["warnings"] == []
    assert "not running" in choice(ended, "dismiss")["summary"]


def test_dismiss_deletes_only_the_record(
    repo: Path, states: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = add_session(repo, "a")
    states[sid] = "unknown"
    forces: list[bool] = []

    def stopped(record: dict[str, Any], *, caller_id: str = "", force: bool = False) -> int:
        forces.append(force)
        return 0

    monkeypatch.setattr("fovea.commands.session.ensure_stopped", stopped)

    rc, out, err = run_cli(capsys, "remove", sid, "--action", "dismiss")

    assert rc == 0, err and out
    assert "dismissed:" in out and forces == [True]
    assert query.read_session(sid) is None
    assert repo.is_dir()


def test_a_helper_session_gets_the_same_session_choices(
    repo: Path, tmp_path: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    wt = make_worktree(repo, tmp_path)
    ws = make_ws(wt)
    lead = session_lc.start(AgentSessionFacts(tool="claude", native_id="lead", cwd=str(wt)), env=ENV).record
    session_lc.link(str(lead["id"]), str(ws["id"]), "lead", reason="created", env=ENV)
    helper = session_lc.start(AgentSessionFacts(tool="claude", native_id="h", cwd=str(wt)), env=ENV).record
    session_lc.link(str(helper["id"]), str(ws["id"]), "helper", reason="created", env=ENV)
    states[str(lead["id"])] = "not_running"
    states[str(helper["id"])] = "unknown"

    found = plan(capsys, str(helper["id"]))

    assert found["kind"] == "helper" and found["default"] == "dismiss"
    assert actions(found) == ["dismiss", "hide"]


def test_hide_removes_a_row_from_list_and_panel_until_new_activity_or_alert(
    repo: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    hidden = add_session(repo, "a")
    other = add_session(repo, "b")
    states[hidden] = states[other] = "running"

    rc, out, err = run_cli(capsys, "remove", hidden, "--action", "hide")
    assert rc == 0, err and out
    rc, listed, _ = run_cli(capsys, "list", "--no-refresh", "--json")
    assert rc == 0 and hidden not in [e["session_id"] for e in json.loads(listed)["entries"]]
    assert [e["session_id"] for e in panel_entries(capsys)] == [other]
    shown = panel_entries(capsys, "--show-hidden")
    hidden_entry = next(e for e in shown if e["session_id"] == hidden)
    assert hidden_entry["hidden"] is True and hidden_entry["remove_id"] == hidden
    again = plan(capsys, hidden)
    assert again["hidden"] is True and again["default"] == "unhide" and actions(again) == ["unhide", "dismiss"]

    from fovea.lifecycle import attention

    attention.raise_session(hidden, cause="question", request="Which DB?", env=ENV)
    rc, listed, _ = run_cli(capsys, "list", "--no-refresh", "--json")
    assert rc == 0 and hidden in [e["session_id"] for e in json.loads(listed)["entries"]]


def test_new_activity_returns_a_hidden_row_and_unhide_brings_it_back_directly(
    repo: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    active = add_session(repo, "a")
    unhidden = add_session(repo, "b")
    states[active] = states[unhidden] = "running"
    run_cli(capsys, "remove", active, "--action", "hide")
    run_cli(capsys, "remove", unhidden, "--action", "hide")

    session_lc.set_activity(active, "working", env=ENV)
    ids = {e["session_id"] for e in panel_entries(capsys)}
    assert active in ids and unhidden not in ids

    rc, out, err = run_cli(capsys, "remove", unhidden, "--action", "unhide")
    assert rc == 0 and "unhidden:" in out, err

    assert {e["session_id"] for e in panel_entries(capsys)} == {active, unhidden}


def test_a_merged_workstream_offers_finish_first_and_finish_removes_it(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_github: None,
    states: dict[str, str], capsys: pytest.CaptureFixture[str],
) -> None:
    wt = make_worktree(repo, tmp_path)
    ws = make_ws(wt)
    workstream_lc.update(wt, lambda rec: {**rec, "stage": "done"}, env=ENV)
    states[str(ws["id"])] = "not_running"
    stub_landing(monkeypatch)

    found = plan(capsys, str(ws["id"]))

    assert found["default"] == "finish" and actions(found) == ["finish", "hide"]
    assert "remove its worktree and branch" in choice(found, "finish")["summary"]
    rc, out, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "finish")

    assert rc == 0, err and out
    assert not wt.exists() and not git_adapter.branch_exists(repo, BRANCH)
    assert query.read_workstream(wt) is None and query.read_index(str(ws["id"])) is None


def test_drop_shows_the_full_summary_and_refuses_when_facts_change(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, states: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = make_worktree(repo, tmp_path)
    ws = make_ws(wt)
    states[str(ws["id"])] = "not_running"
    monkeypatch.setattr(
        forge, "find_pr", lambda repo, branch, **_: PrFacts(number=12, state="open", url="u", title="t")
    )
    closed: list[int] = []
    monkeypatch.setattr(forge, "close_pr", lambda repo, number, **_: closed.append(number))
    monkeypatch.setattr(git_adapter, "remote_branch_present", lambda cwd, branch, remote="origin": False)

    found = plan(capsys, str(ws["id"]))
    drop = choice(found, "drop")

    assert found["default"] == "hide" and actions(found) == ["hide", "drop"]
    assert f"worktree: {wt}" in drop["summary"]
    assert f"branch: {BRANCH}" in drop["summary"]
    assert "unpushed commits (1)" in drop["summary"]
    assert "closes PR #12 without merging" in drop["summary"]
    assert "Deleted local work may be unrecoverable" in drop["summary"]
    assert re.fullmatch(r"[0-9a-f]{12}", drop["confirm"])

    (wt / "notes.txt").write_text("new\n", encoding="utf-8")
    rc, out, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "drop", "--confirm", drop["confirm"])

    assert rc == 3
    assert wt.is_dir() and query.read_workstream(wt) is not None
    newer = re.search(r"--confirm ([0-9a-f]{12})", err + out)
    assert newer is not None and "notes.txt" in err + out
    rc, out, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "drop", "--confirm", newer.group(1))

    assert rc == 0, err and out
    assert not wt.exists() and query.read_index(str(ws["id"])) is None
    assert closed == [12] and "dropped:" in out


def test_a_worktree_without_a_record_offers_hide_then_drop(
    repo: Path, tmp_path: Path, no_github: None, states: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = make_worktree(repo, tmp_path, "loose")
    projects.register_quietly(repo, ENV)
    entry = next(e for e in panel_entries(capsys) if e["kind"] == "worktree")
    assert entry["remove_id"] == str(wt)

    found = plan(capsys, entry["remove_id"])
    drop = choice(found, "drop")

    assert found["kind"] == "worktree" and found["default"] == "hide"
    assert actions(found) == ["hide", "drop"]
    assert f"worktree: {wt}" in drop["summary"] and "branch: loose" in drop["summary"]
    rc, out, err = run_cli(capsys, "remove", entry["remove_id"], "--action", "drop", "--confirm", drop["confirm"])

    assert rc == 0, err and out
    assert not wt.exists() and not git_adapter.branch_exists(repo, "loose")


def test_a_workstream_on_the_main_checkout_can_be_forgotten_without_touching_files_or_branches(
    repo: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    ws = workstream_lc.create(
        repo, slug="on main", tickets=[], branch="main", origin="request", env=ENV
    )
    lead = session_lc.start(AgentSessionFacts(tool="claude", native_id="lead", cwd=str(repo)), env=ENV).record
    session_lc.link(str(lead["id"]), str(ws["id"]), "lead", reason="created", env=ENV)
    states[str(lead["id"])] = "running"

    found = plan(capsys, str(ws["id"]))
    assert found["default"] == "forget" and actions(found) == ["forget", "hide"]
    assert "Record only" in choice(found, "forget")["warnings"][0]

    rc, out, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "forget")

    assert rc == 0 and "forgotten:" in out, err
    assert query.read_workstream(repo) is None and query.read_index(str(ws["id"])) is None
    assert (repo / "README.md").is_file() and git_adapter.branch_exists(repo, "main")
    kept = query.read_session(str(lead["id"]))
    assert kept is not None and "workstream_id" not in kept


def test_forgetting_is_refused_for_a_linked_worktree(
    repo: Path, tmp_path: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    wt = make_worktree(repo, tmp_path)
    ws = make_ws(wt)

    rc, _, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "forget")

    assert rc == 3 and "not offered" in err
    assert query.read_workstream(wt) is not None and wt.is_dir()


def remote_session(native: str) -> dict[str, Any]:
    now = "2026-12-22T09:00:00Z"
    return {
        "schema_version": 0, "id": f"agy-{native}", "tool": "agy", "native_id": native, "state": "open",
        "cwd": "/home/e/repo", "repo": "acme/widget", "started_at": now, "updated_at": now,
    }


def remote_workstream(ident: str, stage: str, path: str) -> dict[str, Any]:
    return {
        "id": ident, "path": path, "status": "ok", "reason": "",
        "record": {"schema_version": 0, "id": ident, "slug": f"{stage} ws", "stage": stage},
    }


@pytest.fixture
def remote_cache() -> None:
    done = "ws-000000000001"
    unfinished = "ws-000000000002"
    store.write_cache_host(REMOTE, {
        "schema_version": 0, "host_id": REMOTE,
        "sessions": [remote_session("r1")],
        "running_checks": [{"session_id": "agy-r1", "state": "running"}],
        "workstreams": [
            remote_workstream(done, "done", "/home/e/done"),
            remote_workstream(unfinished, "wip", "/home/e/open"),
        ],
        "unlinked_worktrees": [{"path": "/home/e/loose", "branch": "loose", "repo": "/home/e/repo"}],
        "joins": [],
    })


def test_another_hosts_row_offers_hide_and_the_command_only(
    remote_cache: None, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    found = plan(capsys, "agy-r1", "--host", REMOTE[:8])

    assert found["local"] is False and found["default"] == "hide"
    assert actions(found) == ["hide", "command"]
    command = choice(found, "command")
    assert command["runnable"] is False and command["command"] == "fovea dismiss agy-r1"
    assert "host" in command["summary"]

    rc, _, err = run_cli(capsys, "remove", "agy-r1", "--host", REMOTE[:8], "--action", "dismiss")
    assert rc == 3 and "nothing remote is changed" in err
    assert query.read_session("agy-r1") is None


def test_remove_takes_the_hosts_name_and_prints_no_id(
    remote_cache: None, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert plan(capsys, "agy-r1", "--host", "Other computer")["local"] is False

    rc, _, err = run_cli(capsys, "remove", "agy-r1", "--host", "Other computer", "--action", "dismiss")

    assert rc == 3 and "belongs to host Other computer" in err and REMOTE[:8] not in err


def test_remote_workstreams_and_worktrees_name_their_own_hosts_command(
    remote_cache: None, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    finished = plan(capsys, "ws-000000000001", "--host", REMOTE[:8])
    dropped_ws = plan(capsys, "ws-000000000002", "--host", REMOTE[:8])
    dropped_wt = plan(capsys, "/home/e/loose", "--host", REMOTE[:8])

    assert choice(finished, "command")["command"] == "fovea finish --dir /home/e/done"
    assert choice(dropped_ws, "command")["command"] == "fovea drop ws-000000000002"
    assert choice(dropped_wt, "command")["command"] == "fovea drop /home/e/loose"


def test_a_remote_row_can_be_hidden_on_this_machine_and_shown_again(
    remote_cache: None, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, err = run_cli(capsys, "remove", "agy-r1", "--host", REMOTE[:8], "--action", "hide")
    assert rc == 0 and "hidden:" in out, err
    assert "agy-r1" not in [e["session_id"] for e in panel_entries(capsys)]
    listed = panel_entries(capsys, "--show-hidden")
    assert next(e for e in listed if e["session_id"] == "agy-r1")["hidden"] is True

    rc, out, err = run_cli(capsys, "remove", "agy-r1", "--host", REMOTE[:8], "--action", "unhide")
    assert rc == 0 and "unhidden:" in out, err
    assert "agy-r1" in [e["session_id"] for e in panel_entries(capsys)]


def test_an_unreachable_hosts_row_can_also_be_hidden(
    remote_cache: None, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    store.write_cache_host(REMOTE, {"schema_version": 0, "host_id": REMOTE, "collect_error": "unreachable"})
    host_entry = next(e for e in panel_entries(capsys) if e["kind"] == "host")

    found = plan(capsys, f"host:{REMOTE[:8]}")

    assert host_entry["remove_id"] == f"host:{REMOTE[:8]}"
    assert found["kind"] == "host" and found["default"] == "hide" and actions(found) == ["hide"]
    rc, out, err = run_cli(capsys, "remove", f"host:{REMOTE[:8]}", "--action", "hide")
    assert rc == 0, err and out
    assert all(e["kind"] != "host" for e in panel_entries(capsys))
    assert any(e["kind"] == "host" and e["hidden"] for e in panel_entries(capsys, "--show-hidden"))


def test_an_ambiguous_id_needs_the_host_flag(
    remote_cache: None, repo: Path, tmp_path: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    wt = make_worktree(repo, tmp_path, "loose")
    projects.register_quietly(repo, ENV)
    store.write_cache_host(REMOTE, {
        "schema_version": 0, "host_id": REMOTE, "sessions": [], "running_checks": [], "workstreams": [],
        "unlinked_worktrees": [{"path": str(wt), "branch": "loose", "repo": "/home/e/repo"}], "joins": [],
    })
    entries = [e for e in panel_entries(capsys) if e["kind"] == "worktree"]
    assert len(entries) == 2 and len({e["host"] for e in entries}) == 2

    rc, _, err = run_cli(capsys, "remove", str(wt), "--plan")
    assert rc != 0 and "matches several rows" in err and "--host" in err
    assert "Other computer" in err and REMOTE[:8] not in err
    for entry in entries:
        found = plan(capsys, str(wt), "--host", entry["host"])
        assert found["id"] == str(wt)


def test_drop_requires_confirm_and_never_prompts_even_on_a_tty(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, states: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = make_worktree(repo, tmp_path)
    ws = make_ws(wt)
    states[str(ws["id"])] = "not_running"
    reads: list[str] = []

    class FakeTty:
        def isatty(self) -> bool:
            return True

        def readline(self) -> str:
            reads.append("read")
            return "y\n"

    monkeypatch.setattr("sys.stdin", FakeTty())

    rc, _, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "drop")

    assert rc == 3 and "--confirm" in err and "plan" in err
    assert reads == []
    assert wt.is_dir() and query.read_workstream(wt) is not None


def test_a_finish_that_would_do_nothing_is_unavailable_and_refused(
    tmp_path: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    ws = workstream_lc.create(
        plain, slug="plain", tickets=[], branch="main", origin="request", env=ENV
    )
    workstream_lc.update(plain, lambda rec: {**rec, "stage": "done"}, env=ENV)

    found = plan(capsys, str(ws["id"]))
    finish = choice(found, "finish")

    assert found["default"] == "hide" and finish["runnable"] is False
    assert choice(found, "hide")["default"] is True
    assert "Finish unavailable" in finish["warnings"][0]
    rc, _, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "finish")
    assert rc == 3 and "not a git worktree" in err
    assert query.read_workstream(plain) is not None and query.read_index(str(ws["id"])) is not None


def test_finish_forwards_session_and_tool(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, states: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from fovea.commands import finish_shared

    wt = make_worktree(repo, tmp_path)
    ws = make_ws(wt)
    workstream_lc.update(wt, lambda rec: {**rec, "stage": "done"}, env=ENV)
    states[str(ws["id"])] = "not_running"
    seen: dict[str, Any] = {}

    def fake(path: Path, **kwargs: Any) -> finish_shared.FinishResult:
        seen.update(path=path, **kwargs)
        return finish_shared.FinishResult(0, removed=True)

    monkeypatch.setattr("fovea.commands.remove.finish_cmd.finish_worktree", fake)

    rc, _, err = run_cli(
        capsys, "remove", str(ws["id"]), "--action", "finish", "--session", "claude-abc", "--tool", "claude",
        "--branch", BRANCH, "--ticket-closed",
    )

    assert rc == 0, err
    assert seen["path"] == wt and seen["session"] == "claude-abc" and seen["tool"] == "claude"
    assert seen["branch"] == BRANCH and seen["ticket_closed"] is True


def test_a_shortcut_ticketed_workstream_finishes_with_ticket_closed(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, states: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = make_worktree(repo, tmp_path)
    ws = workstream_lc.create(
        wt, slug="add widget", tickets=[{"provider": "shortcut", "id": "123", "title": "Add widget"}],
        branch=BRANCH, origin="ticket", env=ENV,
    )
    workstream_lc.update(wt, lambda rec: {**rec, "stage": "done"}, env=ENV)
    states[str(ws["id"])] = "not_running"
    stub_landing(monkeypatch)

    found = plan(capsys, str(ws["id"]))
    assert found["default"] == "finish-closed"
    assert actions(found) == ["finish-closed", "finish", "hide"]
    assert "Close its Shortcut tickets" in choice(found, "finish-closed")["warnings"][0]

    rc, out, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "finish")
    assert rc == 3 and wt.is_dir()

    rc, out, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "finish-closed")
    assert rc == 0, err and out
    assert not wt.exists()


def test_a_row_that_returned_on_activity_does_not_hide_again_when_activity_clears(
    repo: Path, tmp_path: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.lifecycle import attention

    wt = make_worktree(repo, tmp_path)
    ws = make_ws(wt)
    wsid = str(ws["id"])

    def listed() -> set[str]:
        rc, out, err = run_cli(capsys, "list", "--no-refresh", "--json")
        assert rc == 0, err
        return {str(e["workstream_id"]) for e in json.loads(out)["entries"]}

    run_cli(capsys, "remove", wsid, "--action", "hide")
    assert wsid not in listed()

    attention.raise_workstream(wt, cause="review-stalled", request="stuck", env=ENV)
    assert wsid in listed()
    assert len(query.read_hidden()) == 1

    attention.clear_workstream(wt, cleared_by="human", resolution="dismissed", env=ENV)
    assert wsid in listed()

    other = add_session(repo, "a")
    states[other] = "unknown"
    rc, out, err = run_cli(capsys, "remove", other, "--action", "hide")
    assert rc == 0, err and out
    remaining = query.read_hidden()
    assert all(not key.endswith(f":workstream:{wsid}") for key in remaining)
    assert wsid in listed()


def test_remote_commands_quote_paths_with_spaces(
    states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    done = "ws-000000000003"
    main = "ws-000000000004"
    path = "/home/e/My Project/wt"
    store.write_cache_host(REMOTE, {
        "schema_version": 0, "host_id": REMOTE, "sessions": [], "running_checks": [],
        "workstreams": [
            remote_workstream(done, "done", path),
            remote_workstream(main, "wip", "/home/e/repo") | {"common_dir": "/home/e/repo/.git"},
        ],
        "unlinked_worktrees": [{"path": "/home/e/My Project/loose", "branch": "loose", "repo": "/home/e/repo"}],
        "joins": [],
    })

    finished = plan(capsys, done, "--host", REMOTE[:8])
    dropped = plan(capsys, "/home/e/My Project/loose", "--host", REMOTE[:8])
    main_checkout = plan(capsys, main, "--host", REMOTE[:8])

    assert choice(finished, "command")["command"] == "fovea finish --dir '/home/e/My Project/wt'"
    assert choice(dropped, "command")["command"] == "fovea drop '/home/e/My Project/loose'"
    assert choice(main_checkout, "command")["command"] == f"fovea remove {main} --action forget"


def test_hiding_a_helper_keeps_it_hidden_when_forget_unlinks_it(
    repo: Path, states: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    ws = workstream_lc.create(
        repo, slug="on main", tickets=[], branch="main", origin="request", env=ENV
    )
    helper = session_lc.start(
        AgentSessionFacts(tool="claude", native_id="h", cwd=str(repo)), env=ENV
    ).record
    sid = str(helper["id"])
    session_lc.link(sid, str(ws["id"]), "helper", reason="created", env=ENV)
    states[sid] = "unknown"

    rc, out, err = run_cli(capsys, "remove", sid, "--action", "hide")
    assert rc == 0, err and out
    rc, out, err = run_cli(capsys, "remove", str(ws["id"]), "--action", "forget")
    assert rc == 0, err and out
    assert "workstream_id" not in (query.read_session(sid) or {})

    rc, out, err = run_cli(capsys, "list", "--no-refresh", "--json")
    assert rc == 0, err
    assert sid not in {str(e["session_id"]) for e in json.loads(out)["entries"]}

    rc, out, err = run_cli(capsys, "remove", sid, "--action", "unhide")
    assert rc == 0, err and out
    rc, out, err = run_cli(capsys, "list", "--no-refresh", "--json")
    assert rc == 0, err
    assert sid in {str(e["session_id"]) for e in json.loads(out)["entries"]}


def test_dropping_a_hidden_worktree_clears_its_hidden_entry_and_a_new_one_shows(
    repo: Path, tmp_path: Path, no_github: None, states: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = make_worktree(repo, tmp_path, "loose")
    projects.register_quietly(repo, ENV)

    rc, out, err = run_cli(capsys, "remove", str(wt), "--action", "hide")
    assert rc == 0, err and out
    assert len(query.read_hidden()) == 1

    found = plan(capsys, str(wt))
    drop = choice(found, "drop")
    rc, out, err = run_cli(capsys, "remove", str(wt), "--action", "drop", "--confirm", drop["confirm"])
    assert rc == 0, err and out
    assert query.read_hidden() == {}

    git(repo, "worktree", "add", "-q", "-b", "fresh", str(wt))
    projects.register_quietly(repo, ENV)
    rc, out, err = run_cli(capsys, "list", "--no-refresh", "--json")
    assert rc == 0, err
    assert str(wt) in {str(e["path"]) for e in json.loads(out)["entries"] if e["kind"] == "worktree"}
