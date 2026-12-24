"""A finish whose checkout removal fails stays `cleanup-pending` until a retry removes it."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import git, stub_landing
from fovea import cli
from fovea.adapters.worktree import git as git_adapter
from fovea.adapters.worktree import landing as probes
from fovea.contracts import AgentSessionFacts, StopResult
from fovea.lifecycle import attention
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query

ENV = LifecycleEnv()
BRANCH = "Is7-add-widget"


@pytest.fixture
def ws(state_root: Path, repo: Path, tmp_path: Path) -> Path:
    wt = tmp_path / BRANCH
    git(repo, "worktree", "add", "-q", "-b", BRANCH, str(wt))
    workstream_lc.create(wt, slug="add-widget", tickets=[], branch=BRANCH, origin="ticket", env=ENV)
    return wt


def finish(folder: Path, *extra: str) -> int:
    return cli.main(["finish", "--tool", "claude", "--dir", str(folder), *extra])


def pending() -> list[dict[str, Any]]:
    return [e for e in query.list_index() if "cleanup" in e]


def refuse_removal(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Make `git worktree remove` fail until the returned function is called."""
    real = git_adapter.remove_worktree

    def refuse(cwd: object, path: object, *, force: bool = False) -> None:
        raise git_adapter.GitError("git worktree remove failed: busy")

    monkeypatch.setattr("fovea.adapters.worktree.git.remove_worktree", refuse)
    return lambda: monkeypatch.setattr("fovea.adapters.worktree.git.remove_worktree", real)


def logged_closes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    outcomes: list[str] = []
    real = workstream_lc.close_removed

    def spy(workstream_id: str, record: Any, **kw: Any) -> None:
        outcomes.append(str(kw.get("outcome")))
        real(workstream_id, record, **kw)

    monkeypatch.setattr("fovea.lifecycle.workstream.close_removed", spy)
    return outcomes


def forbid_close_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    def repeated(*_: object, **__: object) -> None:
        raise AssertionError("close step repeated")

    for target in (
        "fovea.lifecycle.session.release_for_close",
        "fovea.lifecycle.reviews.finish_stage",
        "fovea.adapters.forge.github.find_pr",
    ):
        monkeypatch.setattr(target, repeated)


def test_a_retry_after_a_refused_removal_removes_the_checkout_and_the_record(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    closes = logged_closes(monkeypatch)
    allow = refuse_removal(monkeypatch)
    assert finish(ws) == 3
    assert pending() and paths.workstream_path(ws).is_file() and closes == []

    allow()
    forbid_close_steps(monkeypatch)
    capsys.readouterr()
    assert finish(ws) == 0

    assert not ws.exists() and not git_adapter.branch_exists(repo, BRANCH)
    assert query.list_index() == [] and closes == ["finished"]
    assert f"Finished {BRANCH}" in capsys.readouterr().out


def test_a_branch_left_behind_is_deleted_by_a_retry_from_the_base_checkout(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_landing(monkeypatch)
    real = probes.delete_branch_at
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", lambda cwd, branch, tip: "ref is locked")
    assert finish(ws) == 3
    assert not ws.exists() and pending()

    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", real)
    assert finish(repo) == 0

    assert not git_adapter.branch_exists(repo, BRANCH) and query.list_index() == []


def test_a_locked_checkout_stays_pending_until_the_shutdown_command_removes_it(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_landing(monkeypatch)
    calls: list[tuple[list[str], object]] = []
    monkeypatch.setattr("fovea.adapters.worktree.landing.locked_paths", lambda cwd: {str(ws)})
    monkeypatch.setattr(
        "fovea.adapters.agent.claude.schedule_shutdown",
        lambda native_id, **kw: calls.append((kw["then"], kw.get("cwd"))) or StopResult(stopped=True),
    )
    sid = "claude-me"
    record = query.read_workstream(ws)
    assert record is not None
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="me", cwd=str(ws)),
        env=ENV,
        declaration={"workstream_id": record.record["id"], "purpose_source": "launcher", "role": "lead"},
    )
    assert cli.main(["finish", "--session", sid, "--dir", str(ws)]) == 0
    assert pending() and git_adapter.branch_exists(repo, BRANCH)
    [(then, cwd)] = calls
    assert then[:3] == [sys.executable, "-m", "fovea.cli"]
    assert cwd is not None and Path(str(cwd)).resolve() == repo.resolve()

    git(repo, "worktree", "remove", str(ws))
    assert cli.main(then[3:]) == 0

    assert not git_adapter.branch_exists(repo, BRANCH) and query.list_index() == []


def test_a_retry_stops_on_uncommitted_files(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    allow = refuse_removal(monkeypatch)
    assert finish(ws) == 3
    allow()
    (ws / "late.txt").write_text("x\n", encoding="utf-8")

    assert finish(ws) == 4

    assert "late.txt" in capsys.readouterr().out and ws.is_dir() and pending()


def test_a_retry_stops_when_the_branch_has_moved(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    allow = refuse_removal(monkeypatch)
    assert finish(ws) == 3
    allow()
    (ws / "late.txt").write_text("x\n", encoding="utf-8")
    git(ws, "add", ".")
    git(ws, "commit", "-q", "-m", "after the failed finish")

    assert finish(ws) == 3

    assert "handoff=branch-moved" in capsys.readouterr().out and ws.is_dir() and not pending()


def test_a_moved_checkout_returns_to_active_and_finishes_once_its_new_head_lands(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_landing(monkeypatch)
    allow = refuse_removal(monkeypatch)
    assert finish(ws) == 3
    allow()
    git(ws, "commit", "-q", "--allow-empty", "-m", "after the failed finish")
    assert finish(ws) == 3
    assert not pending() and ws.is_dir()

    assert finish(ws) == 0

    assert not ws.exists() and not git_adapter.branch_exists(repo, BRANCH) and query.list_index() == []


def test_a_retry_keeps_a_branch_checked_out_elsewhere(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    real = probes.delete_branch_at
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", lambda cwd, branch, tip: "ref is locked")
    assert finish(ws) == 3
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", real)
    git(repo, "switch", "-q", BRANCH)
    capsys.readouterr()

    assert finish(repo, "--branch", BRANCH) == 3

    assert "checked out at" in capsys.readouterr().out
    assert git_adapter.branch_exists(repo, BRANCH) and pending()


def test_prune_leaves_a_pending_cleanup_to_finish(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    allow = refuse_removal(monkeypatch)
    assert finish(ws) == 3
    allow()
    capsys.readouterr()

    assert cli.main(["worktree", "prune", "--yes", "--dir", str(repo)]) == 0

    assert "cleanup pending" in capsys.readouterr().out
    assert ws.is_dir() and git_adapter.branch_exists(repo, BRANCH) and pending()


def test_a_retry_leaves_a_folder_git_no_longer_knows(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    refuse_removal(monkeypatch)
    assert finish(ws) == 3
    shutil.rmtree(ws)
    git(repo, "worktree", "prune")
    ws.mkdir()
    (ws / "keep.txt").write_text("x\n", encoding="utf-8")

    assert finish(repo) == 3

    assert "handoff=remove-failed" in capsys.readouterr().out and (ws / "keep.txt").is_file() and pending()


@pytest.mark.parametrize("folder_gone", [False, True])
def test_list_marks_a_workstream_awaiting_cleanup(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], folder_gone: bool
) -> None:
    stub_landing(monkeypatch)
    refuse_removal(monkeypatch)
    assert finish(ws) == 3
    if folder_gone:
        git(repo, "worktree", "remove", str(ws))
    capsys.readouterr()

    assert cli.main(["list"]) == 0

    out = capsys.readouterr().out
    assert "[CLEANUP]" in out and "widget" in out.lower()


def test_drop_accepts_a_pending_workstream_whose_folder_is_gone(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    refuse_removal(monkeypatch)
    assert finish(ws) == 3
    ws_id = pending()[0]["id"]
    git(repo, "worktree", "remove", str(ws))
    monkeypatch.setattr("fovea.adapters.worktree.git.remote_branch_present", lambda *_, **__: False)
    capsys.readouterr()

    assert cli.main(["drop", ws_id, "--unattended", "--dir", str(repo)]) != 0
    shown = capsys.readouterr()
    digest = re.search(r"--confirm (\w+)", shown.out + shown.err)
    assert digest and BRANCH in shown.out
    assert cli.main(["drop", ws_id, "--confirm", digest[1], "--dir", str(repo)]) == 0

    assert query.list_index() == []


def test_a_linked_checkout_with_no_record_is_handed_back(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = tmp_path / "leftover"
    git(repo, "worktree", "add", "-q", "-b", "leftover", str(wt))

    assert finish(wt) == 3

    out = capsys.readouterr().out
    assert "handoff=no-record" in out and "fovea worktree prune" in out


def test_the_base_checkout_with_no_record_has_nothing_to_close(
    state_root: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert finish(repo) == 0

    assert "nothing to close" in capsys.readouterr().out


def test_a_new_workstream_in_the_same_folder_leaves_the_pending_cleanup_resumable(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_landing(monkeypatch)
    real = probes.delete_branch_at
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", lambda cwd, branch, tip: "ref is locked")
    assert finish(ws) == 3
    old = pending()[0]["id"]
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", real)
    git(repo, "worktree", "add", "-q", "-b", "Is8-next", str(ws))
    new = workstream_lc.create(ws, slug="next", tickets=[], branch="Is8-next", origin="ticket", env=ENV)
    assert {e["id"] for e in query.list_index()} == {old, new["id"]}

    assert finish(repo) == 0

    assert not git_adapter.branch_exists(repo, BRANCH) and ws.is_dir()
    assert [e["id"] for e in query.list_index()] == [new["id"]]


def test_a_wrong_branch_from_the_base_does_not_report_nothing_to_close(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    refuse_removal(monkeypatch)
    assert finish(ws) == 3
    capsys.readouterr()

    assert finish(repo, "--branch", "Is7-typo") == 1

    shown = capsys.readouterr()
    assert BRANCH in shown.err and "nothing to close" not in shown.out and pending()


def test_one_of_several_pending_cleanups_is_chosen_by_branch(
    ws: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    other = tmp_path / "Is8-next"
    git(repo, "worktree", "add", "-q", "-b", "Is8-next", str(other))
    workstream_lc.create(other, slug="next", tickets=[], branch="Is8-next", origin="ticket", env=ENV)
    allow = refuse_removal(monkeypatch)
    assert finish(ws) == 3 and finish(other) == 3
    allow()
    capsys.readouterr()

    assert finish(repo) == 1
    assert "pass --branch" in capsys.readouterr().err

    assert finish(repo, "--branch", "Is8-next") == 0
    assert not other.exists() and ws.is_dir()
    assert [e["cleanup"]["branch"] for e in pending()] == [BRANCH]


def test_a_legacy_record_in_a_reused_folder_does_not_take_the_finished_id(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_landing(monkeypatch)
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", lambda cwd, branch, tip: "ref is locked")
    assert finish(ws) == 3
    old = pending()[0]["id"]
    git(repo, "worktree", "add", "-q", "-b", "Is8-next", str(ws))
    paths.workstream_path(ws).write_text('{"ticket": 8, "branch": "Is8-next", "phase": "PLAN"}', encoding="utf-8")

    assert finish(repo, "--branch", BRANCH) == 3 and pending()

    new = workstream_lc.ensure_v0(ws, env=ENV)

    assert new is not None and new["id"] != old
    assert {e["id"] for e in query.list_index()} == {old, new["id"]}


def test_drop_of_a_finished_workstream_leaves_a_reused_legacy_folder_alone(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    real = probes.delete_branch_at
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", lambda cwd, branch, tip: "ref is locked")
    assert finish(ws) == 3
    old = pending()[0]["id"]
    git(repo, "worktree", "add", "-q", "-b", "Is8-next", str(ws))
    paths.workstream_path(ws).write_text(
        '{"ticket": 8, "branch": "Is8-next", "phase": "PLAN"}', encoding="utf-8"
    )
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", real)
    monkeypatch.setattr("fovea.adapters.worktree.git.remote_branch_present", lambda *_, **__: False)
    capsys.readouterr()

    assert cli.main(["drop", old, "--unattended", "--dir", str(repo)]) != 0
    shown = capsys.readouterr()
    digest = re.search(r"--confirm (\w+)", shown.out + shown.err)
    assert digest and BRANCH in shown.out and "Is8-next" not in shown.out
    assert cli.main(["drop", old, "--confirm", digest[1], "--dir", str(repo)]) == 0

    assert ws.is_dir() and git_adapter.branch_exists(repo, "Is8-next")
    assert not git_adapter.branch_exists(repo, BRANCH)
    assert paths.workstream_path(ws).is_file() and query.list_index() == []


def test_a_scheduled_cleanup_stops_while_a_session_is_running(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    refuse_removal(monkeypatch)
    assert finish(ws) == 3
    record = query.read_workstream(ws)
    assert record is not None
    ws_id = str(record.record["id"])
    helper = "opencode-ses_child"
    session_lc.start(AgentSessionFacts(tool="opencode", native_id="ses_child", cwd=str(ws)), env=ENV)
    session_lc.link(helper, ws_id, "helper", reason="takeover", env=ENV)
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": lambda rec: session_lc.RUNNING)
    capsys.readouterr()

    assert cli.main(["finish", "--cleanup", ws_id, "--dir", str(repo)]) == 3

    assert "handoff=sessions-running" in capsys.readouterr().out
    assert ws.is_dir() and pending()
    kept = query.read_session(helper)
    assert kept is not None and kept.get("workstream_id") == ws_id


def test_a_released_helper_is_persisted_when_removal_fails_again(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    allow = refuse_removal(monkeypatch)
    assert finish(ws) == 3
    record = query.read_workstream(ws)
    assert record is not None
    ws_id = str(record.record["id"])
    helper = "opencode-ses_helper"
    session_lc.start(AgentSessionFacts(tool="opencode", native_id="ses_helper", cwd=str(ws)), env=ENV)
    session_lc.link(helper, ws_id, "helper", reason="takeover", env=ENV)
    attention.raise_session(helper, cause="question", request="Which DB?", env=ENV)
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": lambda rec: session_lc.UNKNOWN)
    capsys.readouterr()

    assert finish(repo) == 3

    assert "handoff=remove-failed" in capsys.readouterr().out and pending()
    allow()
    capsys.readouterr()
    assert finish(repo) == 0

    assert not ws.exists() and query.list_index() == []
    kept = query.read_session(helper)
    assert kept is not None and "workstream_id" not in kept and kept.get("finished_cwd") == str(ws)


def test_a_cleanup_retry_releases_sessions_linked_after_the_failed_finish(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    allow = refuse_removal(monkeypatch)
    assert finish(ws) == 3
    record = query.read_workstream(ws)
    assert record is not None
    ws_id = record.record["id"]
    for native, role in (("ses_caller", "lead"), ("ses_child", "helper")):
        sid = f"opencode-{native}"
        session_lc.start(AgentSessionFacts(tool="opencode", native_id=native, cwd=str(ws)), env=ENV)
        session_lc.link(sid, ws_id, role, reason="takeover", env=ENV)
    allow()
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": lambda rec: session_lc.UNKNOWN)
    capsys.readouterr()

    rc = cli.main(
        ["finish", "--tool", "opencode", "--session", "opencode-ses_caller", "--dir", str(ws)]
    )

    assert rc == 0 and not ws.exists() and not git_adapter.branch_exists(repo, BRANCH)
    caller = query.read_session("opencode-ses_caller")
    assert caller is not None and "workstream_id" not in caller
    assert caller.get("finished_cwd") == str(ws)
    assert query.read_session("opencode-ses_child") is None
    out = capsys.readouterr().out
    assert "unlinked: opencode-ses_caller" in out and "destroyed: opencode-ses_child" in out


def test_no_row_is_left_for_the_sessions_of_a_finished_workstream(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    record = query.read_workstream(ws)
    assert record is not None
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="lead", cwd=str(ws)),
        env=ENV,
        declaration={"workstream_id": record.record["id"], "purpose_source": "launcher", "role": "lead"},
    )
    session_lc.start(AgentSessionFacts(tool="claude", native_id="spare", cwd=str(repo)), env=ENV)
    sessions = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    spare = {"pid": os.getpid(), "sessionId": "spare", "kind": "bg", "spare": True}
    (sessions / f"{os.getpid()}.json").write_text(json.dumps(spare), encoding="utf-8")

    assert finish(ws) == 0
    capsys.readouterr()
    assert cli.main(["panel", "--no-refresh"]) == 0

    sections = json.loads(capsys.readouterr().out)["sections"]
    assert [e["session_id"] for s in sections for e in s["entries"]] == []


def test_the_parked_session_behind_the_calling_job_does_not_block_finish(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_landing(monkeypatch)
    monkeypatch.setattr("fovea.adapters.agent.claude.schedule_shutdown", lambda native_id, **kw: StopResult(True))
    record = query.read_workstream(ws)
    assert record is not None
    for native, role in (("parked", "helper"), ("job", "lead")):
        session_lc.start(
            AgentSessionFacts(tool="claude", native_id=native, cwd=str(ws)),
            env=ENV,
            declaration={"workstream_id": record.record["id"], "purpose_source": "launcher", "role": role},
        )
    sessions = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    for data in (
        {"pid": os.getpid(), "sessionId": "parked", "kind": "interactive", "parkedJobId": "j1"},
        {"pid": os.getppid(), "sessionId": "job", "kind": "bg", "jobId": "j1"},
    ):
        (sessions / f"{data['pid']}.json").write_text(json.dumps(data), encoding="utf-8")

    assert cli.main(["finish", "--session", "claude-job", "--dir", str(ws)]) == 0
    assert not git_adapter.branch_exists(repo, BRANCH) or pending()
