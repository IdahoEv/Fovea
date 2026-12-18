"""Worktree removal guards and cleanup modes for `fovea worktree remove` and `prune`."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from conftest import git, make_repo, stub_landing
from fovea import cli
from fovea.adapters.worktree import git as git_adapter
from fovea.adapters.worktree import landing as probes
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import attention
from fovea.lifecycle import close as close_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.telemetry.events import TelemetryError

ENV = LifecycleEnv()
BRANCH = "Is9-remove-guards"


def add_worktree(repo: Path, path: Path, branch: str = BRANCH) -> Path:
    git(repo, "worktree", "add", "-q", "-b", branch, str(path))
    return path


def make_workstream(wt: Path, branch: str = BRANCH, *, tickets: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return workstream_lc.create(
        wt,
        slug="remove guards",
        tickets=tickets or [],
        branch=branch,
        origin="ticket",
        env=ENV,
    )


@pytest.fixture
def wt_with_ticket(repo: Path, tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "github", "id": "7"}])
    return wt, ws


def start_session(wt: Path, native: str, **declaration: str) -> str:
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id=native, cwd=str(wt)),
        env=ENV,
        declaration=declaration or None,
    )
    return f"claude-{native}"


def stub_sessions(
    monkeypatch: pytest.MonkeyPatch, states: dict[str, str], *, stoppable: bool = True
) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "fovea.commands.runtime.running_check",
        lambda caller="": lambda rec: states.get(str(rec.get("id", "")), session_lc.NOT_RUNNING),
    )

    def stop(record: dict[str, Any], *, caller_id: str = "", force: bool = False, **_: Any) -> int:
        sid = str(record.get("id", ""))
        calls.append(("stop", sid))
        if not stoppable:
            return 3
        states[sid] = session_lc.NOT_RUNNING
        return 0

    monkeypatch.setattr("fovea.commands.worktree_cleanup.ensure_stopped", stop)
    return calls


def spy_closes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    closes: list[tuple[str, str]] = []
    real = workstream_lc.close_removed

    def spy(workstream_id: str, record: Any, **kw: Any) -> None:
        closes.append((workstream_id, str(kw.get("outcome"))))
        real(workstream_id, record, **kw)

    monkeypatch.setattr("fovea.lifecycle.workstream.close_removed", spy)
    return closes


def telemetry_events(state_root: Path, event_type: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for file in sorted(paths.telemetry_log_dir(state_root).glob("*.jsonl")):
        events.extend(
            line for line in map(json.loads, file.read_text(encoding="utf-8").splitlines())
            if line.get("type") == event_type
        )
    return events


def test_remove_refuses_a_recorded_workstream_and_names_the_consequences(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    (wt / "notes.txt").write_text("keep\n", encoding="utf-8")
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})

    assert cli.main(["worktree", "remove", BRANCH, "--dir", str(repo)]) == 1

    captured = capsys.readouterr()
    assert "refusing to remove" in captured.err
    assert "recorded workstream" in captured.err and "session record" in captured.err
    assert "uncommitted or untracked files" in captured.err
    assert "--cleanup" in captured.err and "--force" in captured.err
    assert wt.is_dir() and query.read_index(ws["id"]) is not None


def test_remove_refuses_a_locked_worktree(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    git(repo, "worktree", "lock", str(wt))

    assert cli.main(["worktree", "remove", BRANCH, "--dir", str(repo)]) == 1

    assert "locked" in capsys.readouterr().err and wt.is_dir()


def test_remove_force_warns_and_leaves_workstream_and_session_state_stale(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    (wt / "notes.txt").write_text("keep\n", encoding="utf-8")

    assert cli.main(["worktree", "remove", BRANCH, "--force", "--dir", str(repo)]) == 0

    captured = capsys.readouterr()
    assert "removed:" in captured.out
    assert "warning: --force" in captured.err and "recorded workstream" in captured.err
    assert not wt.exists()
    assert query.read_index(ws["id"]) is not None
    assert query.read_session(sid) is not None
    assert git_adapter.branch_exists(repo, BRANCH)


def test_remove_cleanup_closes_a_merge_proven_workstream_and_keeps_its_branch(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    closes = spy_closes(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Proceed?", env=ENV)
    stub_sessions(monkeypatch, {sid: session_lc.RUNNING})
    state_dir = paths.worktree_state_dir(wt)
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "pr-draft.json").write_text("{}", encoding="utf-8")

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 0

    out = capsys.readouterr().out
    assert "removed:" in out and f"closed: {ws['id']}" in out
    assert not wt.exists() and not state_dir.exists()
    assert git_adapter.branch_exists(repo, BRANCH)
    assert query.read_index(ws["id"]) is None
    assert query.read_session(sid) is None
    assert closes == [(ws["id"], "finished")]


def test_remove_cleanup_records_a_refreshed_pr_state_after_merge_proof(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 0

    [closed] = telemetry_events(state_root, "workstream.closed")
    assert closed["workstream_id"] == ws["id"] and closed["pr_state"] == "refreshed"


def test_remove_cleanup_failure_after_removal_leaves_a_resumable_pending_close(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "github", "id": "7"}])
    real = workstream_lc.close_removed
    attempts = 0

    def fail_once(*args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TelemetryError("sink unavailable")
        real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.workstream.close_removed", fail_once)

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 1
    assert not wt.exists() and query.read_index(ws["id"]) is not None
    pending_entry = query.read_index(ws["id"])
    assert pending_entry is not None and pending_entry["cleanup"]["handler"] == "close"
    capsys.readouterr()

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None
    [closed] = telemetry_events(state_root, "workstream.closed")
    assert closed["workstream_id"] == ws["id"]
    assert closed["tickets"] == [{"provider": "github", "id": "7"}]


def test_finish_resumes_a_pending_remove_cleanup_from_the_base_checkout(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "github", "id": "7"}])
    real = workstream_lc.close_removed
    attempts = 0

    def fail_once(*args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TelemetryError("sink unavailable")
        real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.workstream.close_removed", fail_once)
    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 1
    capsys.readouterr()

    assert cli.main(["finish", "--dir", str(repo), "--branch", BRANCH]) == 0
    assert query.read_index(ws["id"]) is None
    [closed] = telemetry_events(state_root, "workstream.closed")
    assert closed["workstream_id"] == ws["id"]


@pytest.mark.parametrize("resume_command", ["scheduled", "resume"])
def test_remove_cleanup_failure_resumes_without_deleting_an_unmerged_branch(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], resume_command: str,
) -> None:
    stub_landing(monkeypatch, merged="no")
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    real = workstream_lc.close_removed
    attempts = 0

    def fail_once(*args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TelemetryError("sink unavailable")
        real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.workstream.close_removed", fail_once)
    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 1
    capsys.readouterr()

    command = (
        ["finish", "--cleanup", ws["id"], "--dir", str(repo)]
        if resume_command == "scheduled" else ["finish", "--dir", str(repo)]
    )
    assert cli.main(command) == 0
    assert query.read_index(ws["id"]) is None
    assert git_adapter.branch_exists(repo, BRANCH)


def test_finish_does_not_close_a_pending_cleanup_whose_checkout_still_exists(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    from fovea.lifecycle import close as close_lc

    real = close_lc.remove_then_complete
    interrupted = True

    def interrupt(*args: Any, **kwargs: Any) -> Any:
        if interrupted:
            kwargs["prepare"]()
            raise ValueError("interrupted before removal")
        return real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.close.remove_then_complete", interrupt)
    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 1
    assert wt.is_dir() and query.read_index(ws["id"])["cleanup"]["handler"] == "close"
    capsys.readouterr()

    assert cli.main(["finish", "--dir", str(repo)]) != 0
    assert wt.is_dir() and query.read_index(ws["id"]) is not None
    interrupted = False
    git(repo, "worktree", "remove", str(wt))
    capsys.readouterr()
    assert cli.main(["finish", "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None
    assert git_adapter.branch_exists(repo, BRANCH)


def test_remove_cleanup_of_a_detached_worktree_stays_resumable(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = tmp_path / "detached"
    git(repo, "worktree", "add", "-q", "--detach", str(wt))
    ws = make_workstream(wt)
    real = workstream_lc.close_removed
    attempts = 0

    def fail_once(*args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TelemetryError("sink unavailable")
        real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.workstream.close_removed", fail_once)
    assert cli.main(["worktree", "remove", str(wt), "--cleanup", "--dir", str(repo)]) == 1
    pending = query.read_index(ws["id"])
    assert pending is not None and pending["cleanup"]["handler"] == "close"
    assert pending["cleanup"]["branch"] and pending["cleanup"]["head"]
    capsys.readouterr()

    assert cli.main(["finish", "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None


def test_remove_cleanup_failed_git_removal_discards_pending_state(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})

    def refuse(cwd: object, path: object, *, force: bool = False) -> None:
        raise git_adapter.GitError("busy")

    monkeypatch.setattr(git_adapter, "remove_worktree", refuse)
    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 1

    index = query.read_index(ws["id"])
    assert wt.is_dir() and index is not None and "cleanup" not in index
    assert query.read_session(sid) is not None


def test_remove_cleanup_refuses_the_calling_session_inside_the_worktree(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "caller", workstream_id=ws["id"], role="lead")
    calls = stub_sessions(monkeypatch, {sid: session_lc.RUNNING})
    monkeypatch.setattr("fovea.commands.runtime.env_caller_session_id", lambda: sid)

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 3

    assert f"the calling session {sid} is inside the worktree" in capsys.readouterr().err
    assert wt.is_dir() and query.read_index(ws["id"]) is not None
    assert query.read_session(sid) is not None and calls == []


def test_remove_cleanup_closes_an_unmerged_workstream_as_dropped(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_landing(monkeypatch, merged="no")
    closes = spy_closes(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 0

    assert query.read_index(ws["id"]) is None
    assert git_adapter.branch_exists(repo, BRANCH)
    assert closes == [(ws["id"], "dropped")]


def test_remove_cleanup_stops_an_unrecorded_worktrees_running_session_and_clears_its_alert(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    sid = start_session(wt, "stray")
    attention.raise_session(sid, cause="question", request="Proceed?", env=ENV)
    calls = stub_sessions(monkeypatch, {sid: session_lc.RUNNING})

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 0

    assert ("stop", sid) in calls
    assert not wt.exists() and query.read_session(sid) is None
    assert git_adapter.branch_exists(repo, BRANCH)


def test_remove_cleanup_refuses_when_a_session_cannot_be_stopped(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    sid = start_session(wt, "stray")
    stub_sessions(monkeypatch, {sid: session_lc.RUNNING}, stoppable=False)

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) != 0

    assert "could not be stopped" in capsys.readouterr().err
    assert wt.is_dir() and query.read_session(sid) is not None


def test_remove_cleanup_refuses_a_dirty_tree(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    (wt / "notes.txt").write_text("keep\n", encoding="utf-8")

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 1

    assert "uncommitted or untracked files" in capsys.readouterr().err
    assert (wt / "notes.txt").is_file()


def test_remove_flags_cleanup_and_force_are_mutually_exclusive(
    state_root: Path, repo: Path, tmp_path: Path
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    with pytest.raises(SystemExit) as exc:
        cli.main(["worktree", "remove", BRANCH, "--cleanup", "--force", "--dir", str(repo)])
    assert exc.value.code == 2
    assert wt.is_dir()


def test_prune_default_skips_a_recorded_workstream(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)

    assert cli.main(["worktree", "prune", "--yes", "--dir", str(repo)]) == 0

    out = capsys.readouterr().out
    assert f"SKIP    {BRANCH}" in out and "recorded workstream" in out
    assert wt.is_dir() and query.read_index(ws["id"]) is not None
    assert git_adapter.branch_exists(repo, BRANCH)


def test_prune_default_lists_a_stale_record_without_removing_it(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    shutil.rmtree(wt)
    git(repo, "worktree", "prune")

    assert cli.main(["worktree", "prune", "--dir", str(repo)]) == 0

    out = capsys.readouterr().out
    assert ws["id"] in out and "stale record" in out and "--cleanup" in out
    assert query.read_index(ws["id"]) is not None


def test_prune_cleanup_finishes_a_recorded_workstream(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    closes = spy_closes(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    assert f"REMOVED {BRANCH}" in capsys.readouterr().out
    assert not wt.exists() and not git_adapter.branch_exists(repo, BRANCH)
    assert query.read_index(ws["id"]) is None
    assert closes == [(ws["id"], "finished")]


def test_prune_cleanup_keeps_a_candidate_when_finish_hands_off(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    workstream_lc.update(
        wt, lambda rec: {**rec, "tickets": [{"provider": "shortcut", "id": "1"}]}, env=ENV
    )

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1

    out = capsys.readouterr().out
    assert f"KEPT    {BRANCH}" in out and "handoff=shortcut" in out
    assert wt.is_dir() and query.read_index(ws["id"]) is not None


def test_prune_cleanup_refuses_the_calling_session_inside_a_candidate(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "caller", workstream_id=ws["id"], role="lead")
    calls = stub_sessions(monkeypatch, {sid: session_lc.RUNNING})
    monkeypatch.setattr("fovea.commands.runtime.env_caller_session_id", lambda: sid)

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1

    out = capsys.readouterr().out
    assert f"KEPT    {BRANCH}" in out and f"the calling session {sid} is inside" in out
    assert wt.is_dir() and query.read_index(ws["id"]) is not None
    assert query.read_session(sid) is not None and calls == []


def test_prune_cleanup_delete_remote_deletes_a_finished_branch_on_origin(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    make_workstream(wt)
    head = git_adapter.head_sha(wt, f"refs/heads/{BRANCH}")
    calls: list[tuple[str, str, str]] = []

    def delete(cwd: str | Path, branch: str, remote: str = "origin", *, only_at: str = "") -> str:
        calls.append((str(cwd), branch, only_at))
        return ""

    monkeypatch.setattr("fovea.commands.prune.git.delete_remote_branch", delete)

    assert cli.main([
        "worktree", "prune", "--cleanup", "--delete-remote", "--yes", "--dir", str(repo),
    ]) == 0

    assert not wt.exists() and calls == [(str(repo), BRANCH, head)]


def test_prune_cleanup_delete_remote_failure_keeps_the_candidate_reported(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    make_workstream(wt)
    monkeypatch.setattr(
        "fovea.commands.prune.git.delete_remote_branch", lambda *a, **kw: "remote rejected"
    )

    assert cli.main([
        "worktree", "prune", "--cleanup", "--delete-remote", "--yes", "--dir", str(repo),
    ]) == 1

    out = capsys.readouterr().out
    assert f"KEPT    {BRANCH}" in out and "remote kept: remote rejected" in out


def test_prune_cleanup_reports_a_stopped_finish_verdict_with_its_reason(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    from dataclasses import replace

    from fovea.commands import landing as landing_commands

    real_collect = landing_commands.collect
    calls: list[str] = []

    def collect(worktree: Path, branch: str) -> Any:
        calls.append(branch)
        facts = real_collect(worktree, branch)
        return facts if len(calls) == 1 else replace(facts, head_matches="ahead")

    monkeypatch.setattr("fovea.commands.landing.collect", collect)
    wt = add_worktree(repo, tmp_path / BRANCH)
    make_workstream(wt)

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1

    out = capsys.readouterr().out
    assert f"KEPT    {BRANCH}" in out
    assert "stopped=local-commits" in out and "unpushed local commits" in out


def test_prune_cleanup_does_not_treat_a_finish_no_op_as_removed(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    from fovea.commands import prune as prune_commands

    real_plan = prune_commands.plan
    remote_calls: list[str] = []

    def plan(directory: Path, **kwargs: Any) -> list[Any]:
        candidates = real_plan(directory, **kwargs)
        shutil.rmtree(wt)
        git(repo, "worktree", "prune")
        return candidates

    monkeypatch.setattr("fovea.commands.prune.plan", plan)
    monkeypatch.setattr(
        "fovea.commands.prune.git.delete_remote_branch",
        lambda cwd, branch, **kw: remote_calls.append(branch) or "",
    )

    assert cli.main([
        "worktree", "prune", "--cleanup", "--delete-remote", "--yes", "--dir", str(repo),
    ]) == 1

    out = capsys.readouterr().out
    assert f"KEPT    {BRANCH}" in out and "REMOVED" not in out
    assert remote_calls == [] and query.read_index(ws["id"]) is not None


def test_prune_cleanup_ignores_a_stale_record_from_another_repo(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_repo = make_repo(tmp_path / "repo-b", slug="acme/other")
    other_wt = add_worktree(other_repo, tmp_path / "other-worktree")
    other_ws = make_workstream(other_wt)
    other_sid = start_session(other_wt, "other", workstream_id=other_ws["id"], role="lead")
    shutil.rmtree(other_wt)
    git(other_repo, "worktree", "prune")
    stub_sessions(monkeypatch, {other_sid: session_lc.NOT_RUNNING})

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    assert query.read_index(other_ws["id"]) is not None
    assert query.read_session(other_sid) is not None


def test_drop_of_a_linked_session_keeps_workstream_context(
    state_root: Path, wt_with_ticket: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    wt, ws = wt_with_ticket
    sid = start_session(wt, "helper", workstream_id=ws["id"], role="helper")
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})

    assert cli.main(["drop", sid, "--unattended", "--dir", str(wt)]) != 0
    shown = capsys.readouterr()
    match = re.search(r"--confirm ([0-9a-f]{12})", shown.out + shown.err)
    assert match
    assert cli.main(["drop", sid, "--confirm", match[1], "--dir", str(wt)]) == 0

    [destroyed] = telemetry_events(state_root, "session.destroyed")
    assert destroyed["session_id"] == sid and destroyed["workstream_id"] == ws["id"]
    assert destroyed["tickets"] == [{"provider": "github", "id": "7"}]


def test_prune_cleanup_retries_finish_kept_session_cleanup_after_failure(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "github", "id": "7"}])
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Stale?", env=ENV)
    stub_sessions(monkeypatch, {sid: session_lc.RUNNING})
    real = close_lc.close_sessions
    attempts = 0

    def fail_once(*args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TelemetryError("sink unavailable")
        real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.close.close_sessions", fail_once)

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1
    pending = query.read_index(ws["id"])
    assert pending is not None and pending["cleanup"]["handler"] == "finish"
    assert pending["cleanup"]["session_ids"] == [sid]
    assert query.read_session(sid) is not None

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None and query.read_session(sid) is None
    [destroyed] = [e for e in telemetry_events(state_root, "session.destroyed") if e["session_id"] == sid]
    assert destroyed["tickets"] == [{"provider": "github", "id": "7"}]


def test_prune_force_preserves_last_good_for_later_cleanup_close(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "github", "id": "7"}])

    assert cli.main(["worktree", "prune", "--force", "--yes", "--dir", str(repo)]) == 0
    assert not wt.exists() and query.read_index(ws["id"]) is not None
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    assert query.read_index(ws["id"]) is None
    [closed] = telemetry_events(state_root, "workstream.closed")
    assert closed["tickets"] == [{"provider": "github", "id": "7"}]
    assert closed["repo"] == "acme/widget"


def test_prune_cleanup_resume_deletes_a_branch_left_by_a_failed_remove(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    sid = start_session(wt, "stray")
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})
    real = probes.delete_branch_at
    attempts = 0

    def fail_once(cwd: str | Path, branch: str, tip: str) -> str:
        nonlocal attempts
        attempts += 1
        return "branch busy" if attempts == 1 else real(cwd, branch, tip)

    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", fail_once)

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1
    assert not wt.exists() and git_adapter.branch_exists(repo, BRANCH)
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0
    assert not git_adapter.branch_exists(repo, BRANCH)


def test_drop_of_a_gone_record_logs_the_same_close_metadata_as_prune(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "github", "id": "7"}])
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    shutil.rmtree(wt)
    git(repo, "worktree", "prune")
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})
    monkeypatch.setattr(git_adapter, "remote_branch_present", lambda *_, **__: False)

    assert cli.main(["drop", ws["id"], "--unattended", "--dir", str(repo)]) != 0
    shown = capsys.readouterr()
    match = re.search(r"--confirm ([0-9a-f]{12})", shown.out + shown.err)
    assert match
    assert cli.main(["drop", ws["id"], "--confirm", match[1], "--dir", str(repo)]) == 0

    [closed] = telemetry_events(state_root, "workstream.closed")
    assert closed["workstream_id"] == ws["id"] and closed["outcome"] == "dropped"
    assert closed["tickets"] == [{"provider": "github", "id": "7"}]
    assert closed["repo"] == "acme/widget"


def test_prune_cleanup_logs_a_stale_records_close_with_its_tickets(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "github", "id": "7"}])
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    shutil.rmtree(wt)
    git(repo, "worktree", "prune")
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    [closed] = telemetry_events(state_root, "workstream.closed")
    assert closed["workstream_id"] == ws["id"] and closed["outcome"] == "dropped"
    assert closed["tickets"] == [{"provider": "github", "id": "7"}]
    [destroyed] = [e for e in telemetry_events(state_root, "session.destroyed") if e["session_id"] == sid]
    assert destroyed["workstream_id"] == ws["id"]
    assert destroyed["tickets"] == [{"provider": "github", "id": "7"}]


def test_prune_cleanup_stops_and_destroys_a_recorded_workstreams_alerting_session(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    closes = spy_closes(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "github", "id": "7"}])
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Stale?", env=ENV)
    stub_sessions(monkeypatch, {sid: session_lc.RUNNING})

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    out = capsys.readouterr().out
    assert f"REMOVED {BRANCH}" in out
    assert not wt.exists() and query.read_index(ws["id"]) is None
    assert query.read_session(sid) is None
    assert closes == [(ws["id"], "finished")]
    [destroyed] = [e for e in telemetry_events(state_root, "session.destroyed") if e["session_id"] == sid]
    assert destroyed["tickets"] == [{"provider": "github", "id": "7"}]
    assert destroyed["workstream_id"] == ws["id"]


def test_prune_force_removes_a_worktree_with_pending_finish_cleanup(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    original = git_adapter.remove_worktree

    def refuse(cwd: object, path: object, *, force: bool = False) -> None:
        raise git_adapter.GitError("busy")

    monkeypatch.setattr(git_adapter, "remove_worktree", refuse)
    assert cli.main(["finish", "--tool", "claude", "--dir", str(wt)]) == 3
    capsys.readouterr()
    monkeypatch.setattr(git_adapter, "remove_worktree", original)

    assert cli.main(["worktree", "prune", "--force", "--yes", "--dir", str(repo)]) == 0

    assert f"REMOVED {BRANCH}" in capsys.readouterr().out
    assert not wt.exists() and query.read_index(ws["id"]) is not None


def test_prune_cleanup_skips_a_corrupt_workstream_record_without_crashing(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    make_workstream(wt)
    (wt / ".workstream.json").write_text("{not json", encoding="utf-8")

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    out = capsys.readouterr().out
    assert f"SKIP    {BRANCH}" in out and "unreadable workstream record" in out
    assert wt.is_dir() and (wt / ".workstream.json").is_file()


def test_prune_cleanup_rechecks_worktree_state_at_execution(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    from fovea.commands import prune as prune_commands

    real_plan = prune_commands.plan

    def plan(directory: Path, **kwargs: Any) -> list[Any]:
        candidates = real_plan(directory, **kwargs)
        (wt / "late.txt").write_text("x\n", encoding="utf-8")
        return candidates

    monkeypatch.setattr("fovea.commands.prune.plan", plan)
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1

    out = capsys.readouterr().out
    assert f"KEPT    {BRANCH}" in out and "uncommitted or untracked" in out
    assert wt.is_dir() and (wt / "late.txt").is_file()


def test_prune_cleanup_resumes_a_finish_pending_entry_and_closes_kept_sessions(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Stale?", env=ENV)
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})
    real = probes.delete_branch_at

    def refuse_branch(cwd: str | Path, branch: str, tip: str) -> str:
        return "branch busy"

    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", refuse_branch)
    assert cli.main(["finish", "--tool", "claude", "--dir", str(wt)]) == 3
    pending = query.read_index(ws["id"])
    assert pending is not None and pending["cleanup"]["handler"] == "finish"
    assert pending["cleanup"]["kept"] == [sid]
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", real)
    capsys.readouterr()

    assert cli.main(["worktree", "prune", "--dir", str(repo)]) == 0
    assert "cleanup pending" in capsys.readouterr().out
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None
    assert query.read_session(sid) is None
    assert not git_adapter.branch_exists(repo, BRANCH)


def test_drop_closes_a_pending_session_cleanup_and_destroys_kept_sessions(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Stale?", env=ENV)
    stub_sessions(monkeypatch, {sid: session_lc.RUNNING})
    monkeypatch.setattr(git_adapter, "remote_branch_present", lambda *_, **__: False)
    from fovea.lifecycle import close as close_lc

    real = close_lc.close_sessions
    attempts = 0

    def fail_once(*args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TelemetryError("sink unavailable")
        real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.close.close_sessions", fail_once)
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1
    pending = query.read_index(ws["id"])
    assert pending is not None and pending["cleanup"]["handler"] == "finish"
    capsys.readouterr()

    assert cli.main(["drop", ws["id"], "--unattended", "--dir", str(repo)]) != 0
    shown = capsys.readouterr()
    match = re.search(r"--confirm ([0-9a-f]{12})", shown.out + shown.err)
    assert match
    assert cli.main(["drop", ws["id"], "--confirm", match[1], "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None and query.read_session(sid) is None
    [closed] = telemetry_events(state_root, "workstream.closed")
    assert closed["outcome"] == "finished"


def test_pending_cleanup_refuses_to_destroy_a_running_session(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Stale?", env=ENV)
    states = {sid: session_lc.RUNNING}
    stub_sessions(monkeypatch, states)
    from fovea.lifecycle import close as close_lc

    real = close_lc.close_sessions
    attempts = 0

    def fail_once(*args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TelemetryError("sink unavailable")
        real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.close.close_sessions", fail_once)
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1
    pending = query.read_index(ws["id"])
    assert pending is not None and pending["cleanup"]["handler"] == "finish"

    states[sid] = session_lc.RUNNING
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1
    assert query.read_index(ws["id"]) is not None and query.read_session(sid) is not None

    states[sid] = session_lc.NOT_RUNNING
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None and query.read_session(sid) is None


def test_prune_cleanup_leaves_pending_cleanup_to_finish(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)

    def refuse(cwd: object, path: object, *, force: bool = False) -> None:
        raise git_adapter.GitError("git worktree remove failed: busy")

    monkeypatch.setattr(git_adapter, "remove_worktree", refuse)
    assert cli.main(["finish", "--tool", "claude", "--dir", str(wt)]) == 3
    capsys.readouterr()

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    out = capsys.readouterr().out
    assert f"SKIP    {BRANCH}" in out and "cleanup pending" in out
    assert wt.is_dir() and query.read_index(ws["id"]) is not None


def test_prune_cleanup_removes_an_unrecorded_worktree_and_its_sessions(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    sid = start_session(wt, "stray")
    calls = stub_sessions(monkeypatch, {sid: session_lc.RUNNING})

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    assert f"REMOVED {BRANCH}" in capsys.readouterr().out
    assert ("stop", sid) in calls
    assert not wt.exists() and not git_adapter.branch_exists(repo, BRANCH)
    assert query.read_session(sid) is None


def test_prune_cleanup_closes_a_stale_record_and_its_sessions(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Stale?", env=ENV)
    shutil.rmtree(wt)
    git(repo, "worktree", "prune")
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    assert f"CLOSED  {ws['id']}" in capsys.readouterr().out
    assert query.read_index(ws["id"]) is None
    assert query.read_session(sid) is None


def test_prune_cleanup_skips_a_dirty_recorded_workstream(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    (wt / "notes.txt").write_text("keep\n", encoding="utf-8")

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    out = capsys.readouterr().out
    assert f"SKIP    {BRANCH}" in out and "dirty" in out
    assert (wt / "notes.txt").is_file() and query.read_index(ws["id"]) is not None


def test_prune_force_removes_dirty_ws_proof_despite_guards(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    (wt / "notes.txt").write_text("abandoned\n", encoding="utf-8")

    assert cli.main(["worktree", "prune", "--force", "--yes", "--dir", str(repo)]) == 0

    captured = capsys.readouterr()
    assert f"REMOVED {BRANCH}" in captured.out and "warning: --force" in captured.err
    assert "uncommitted or untracked files" in captured.err
    assert not wt.exists() and not git_adapter.branch_exists(repo, BRANCH)


def test_prune_force_leaves_a_recorded_workstreams_state_stale(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")

    assert cli.main(["worktree", "prune", "--force", "--yes", "--dir", str(repo)]) == 0

    captured = capsys.readouterr()
    assert f"REMOVED {BRANCH}" in captured.out and "recorded workstream" in captured.err
    assert not wt.exists() and not git_adapter.branch_exists(repo, BRANCH)
    assert query.read_index(ws["id"]) is not None
    assert query.read_session(sid) is not None


def test_prune_force_still_requires_merge_proof(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch, merged="no")
    wt = add_worktree(repo, tmp_path / BRANCH)
    (wt / "notes.txt").write_text("dirty\n", encoding="utf-8")

    assert cli.main(["worktree", "prune", "--force", "--yes", "--dir", str(repo)]) == 0

    out = capsys.readouterr().out
    assert f"SKIP    {BRANCH}" in out and "unproven" in out
    assert wt.is_dir() and git_adapter.branch_exists(repo, BRANCH)


def test_remove_cleanup_resumes_its_own_pending_close_entry(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    from fovea.lifecycle import close as close_lc

    real = close_lc.remove_then_complete
    interrupted = True

    def interrupt(*args: Any, **kwargs: Any) -> Any:
        if interrupted:
            kwargs["prepare"]()
            raise ValueError("interrupted before removal")
        return real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.close.remove_then_complete", interrupt)
    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 1
    assert wt.is_dir() and query.read_index(ws["id"])["cleanup"]["handler"] == "close"
    interrupted = False
    capsys.readouterr()

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 0
    assert not wt.exists() and query.read_index(ws["id"]) is None
    assert git_adapter.branch_exists(repo, BRANCH)


def test_prune_force_deletes_a_branch_with_pending_cleanup_and_keeps_record_stale(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    real = probes.delete_branch_at
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", lambda *a: "busy")
    assert cli.main(["finish", "--tool", "claude", "--dir", str(wt)]) == 3
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", real)
    assert git_adapter.branch_exists(repo, BRANCH) and query.read_index(ws["id"]) is not None
    capsys.readouterr()

    assert cli.main(["worktree", "prune", "--force", "--yes", "--dir", str(repo)]) == 0
    assert not git_adapter.branch_exists(repo, BRANCH)
    assert query.read_index(ws["id"]) is not None


def test_cleanup_refuses_a_session_whose_stop_cannot_be_verified(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    monkeypatch.setattr(
        "fovea.commands.runtime.running_check",
        lambda caller="": lambda rec: session_lc.UNKNOWN,
    )
    monkeypatch.setattr("fovea.commands.worktree_cleanup.ensure_stopped", lambda *a, **k: 0)

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 3
    assert "could not be stopped" in capsys.readouterr().err
    assert wt.is_dir() and query.read_session(sid) is not None
    assert query.read_index(ws["id"]) is not None


@pytest.mark.parametrize("mode", ["worktree", "prune"])
def test_failed_unrecorded_cleanup_keeps_session_state(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    sid = start_session(wt, "stray")
    attention.raise_session(sid, cause="question", request="Proceed?", env=ENV)
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})

    def refuse(cwd: object, path: object, *, force: bool = False) -> None:
        raise git_adapter.GitError("busy")

    monkeypatch.setattr(git_adapter, "remove_worktree", refuse)
    args = (
        ["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]
        if mode == "worktree"
        else ["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]
    )
    assert cli.main(args) != 0
    record = query.read_session(sid)
    assert wt.is_dir() and record is not None and attention.open_entries(record)


def test_drop_reports_a_telemetry_failure_as_incomplete(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})
    monkeypatch.setattr(git_adapter, "remote_branch_present", lambda *_, **__: False)
    monkeypatch.setattr(
        "fovea.lifecycle.close.close_sessions",
        lambda *a, **k: (_ for _ in ()).throw(TelemetryError("sink unavailable")),
    )
    assert cli.main(["drop", ws["id"], "--unattended", "--dir", str(repo)]) != 0
    shown = capsys.readouterr()
    match = re.search(r"--confirm ([0-9a-f]{12})", shown.out + shown.err)
    assert match
    assert cli.main(["drop", ws["id"], "--confirm", match[1], "--dir", str(repo)]) == 4
    assert "stays listed" in capsys.readouterr().err
    assert query.read_index(ws["id"]) is not None


def test_prune_cleanup_does_not_stop_sessions_before_a_finish_handoff(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "shortcut", "id": "1"}])
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    calls = stub_sessions(monkeypatch, {sid: session_lc.RUNNING})

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1
    out = capsys.readouterr().out
    assert f"KEPT    {BRANCH}" in out and "handoff=shortcut" in out
    assert calls == [] and wt.is_dir() and query.read_session(sid) is not None


def test_prune_cleanup_delete_remote_survives_a_pending_session_retry(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Stale?", env=ENV)
    stub_sessions(monkeypatch, {sid: session_lc.RUNNING})
    remote_calls: list[str] = []
    monkeypatch.setattr(
        "fovea.commands.prune.git.delete_remote_branch",
        lambda cwd, branch, **kw: remote_calls.append(branch) or "",
    )
    real = close_lc.close_sessions
    attempts = 0

    def fail_once(*args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TelemetryError("sink unavailable")
        real(*args, **kwargs)

    monkeypatch.setattr("fovea.lifecycle.close.close_sessions", fail_once)
    assert cli.main([
        "worktree", "prune", "--cleanup", "--delete-remote", "--yes", "--dir", str(repo),
    ]) == 1
    assert remote_calls == [BRANCH]
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None and query.read_session(sid) is None
    assert remote_calls == [BRANCH]


def test_prune_cleanup_rechecks_a_stale_records_session_at_execution(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    shutil.rmtree(wt)
    git(repo, "worktree", "prune")
    states = {sid: session_lc.NOT_RUNNING}
    calls = stub_sessions(monkeypatch, states, stoppable=False)
    from fovea.commands import prune as prune_commands

    real_plan = prune_commands.plan

    def plan(directory: Path, **kwargs: Any) -> list[Any]:
        candidates = real_plan(directory, **kwargs)
        states[sid] = session_lc.RUNNING
        return candidates

    monkeypatch.setattr("fovea.commands.prune.plan", plan)
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1
    assert f"KEPT    {ws['id']}" in capsys.readouterr().out
    assert ("stop", sid) in calls
    assert query.read_session(sid) is not None and query.read_index(ws["id"]) is not None


def test_prune_closes_a_stale_entry_without_a_repo_field(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    index_path = paths.index_path(ws["id"])
    data = json.loads(index_path.read_text(encoding="utf-8"))
    data.pop("repo", None)
    index_path.write_text(json.dumps(data), encoding="utf-8")
    shutil.rmtree(wt)
    git(repo, "worktree", "prune")
    stub_sessions(monkeypatch, {})

    assert cli.main(["worktree", "prune", "--dir", str(repo)]) == 0
    assert "stale record" in capsys.readouterr().out
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None


def test_pending_resume_rejects_a_non_dict_record(tmp_path: Path) -> None:
    cleanup = {
        "handler": "close", "record": "corrupt", "repo": "acme/widget",
        "base_worktree": "/w", "branch": "b", "head": "h",
    }
    disposition = close_lc.pending_resume(cleanup, tmp_path / "gone")
    assert disposition.obligation == "invalid" and "invalid pending cleanup" in disposition.blocked


def test_prune_flags_cleanup_and_force_are_mutually_exclusive(
    state_root: Path, repo: Path
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["worktree", "prune", "--cleanup", "--force", "--dir", str(repo)])
    assert exc.value.code == 2


def test_prune_skips_an_orphan_branch_with_a_stale_record_until_cleanup_closes_it(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    shutil.rmtree(wt)
    git(repo, "worktree", "prune")

    assert cli.main(["worktree", "prune", "--yes", "--dir", str(repo)]) == 0
    out = capsys.readouterr().out
    assert f"SKIP    {BRANCH}" in out and "stale record" in out
    assert git_adapter.branch_exists(repo, BRANCH)

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0
    assert query.read_index(ws["id"]) is None and not git_adapter.branch_exists(repo, BRANCH)
    assert f"CLOSED  {ws['id']}" in capsys.readouterr().out


def test_prune_cleanup_refuses_a_stale_record_when_its_path_reappears(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    shutil.rmtree(wt)
    git(repo, "worktree", "prune")
    from fovea.commands import prune as prune_commands

    real_plan = prune_commands.plan

    def plan(directory: Path, **kwargs: Any) -> list[Any]:
        candidates = real_plan(directory, **kwargs)
        wt.mkdir()
        return candidates

    monkeypatch.setattr(prune_commands, "plan", plan)
    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 1
    out = capsys.readouterr().out
    assert f"KEPT    {ws['id']}" in out and "exists again" in out
    assert query.read_index(ws["id"]) is not None


def test_prune_cleanup_closes_a_stale_record_whose_missing_tree_is_still_registered(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    shutil.rmtree(wt)

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0
    assert f"CLOSED  {ws['id']}" in capsys.readouterr().out
    assert query.read_index(ws["id"]) is None


def test_cleanup_rechecks_a_session_that_became_active_after_the_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fovea.commands import worktree_cleanup as cleanup_cmd

    states = {"claude-a": session_lc.RUNNING}
    stopped: list[str] = []
    monkeypatch.setattr(
        "fovea.commands.runtime.running_check",
        lambda caller="": lambda rec: states.get(str(rec.get("id")), session_lc.NOT_RUNNING),
    )

    def stop(record: dict[str, Any], **_: Any) -> int:
        stopped.append(str(record["id"]))
        states[str(record["id"])] = session_lc.NOT_RUNNING
        return 0

    monkeypatch.setattr(cleanup_cmd, "ensure_stopped", stop)
    record = {"id": "claude-a"}
    assert cleanup_cmd.stop_sessions(((record, session_lc.NOT_RUNNING),)) == ""
    assert stopped == ["claude-a"]


def test_pending_cleanup_closes_sessions_linked_after_it_was_saved(
    state_root: Path, wt_with_ticket: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wt, ws = wt_with_ticket
    sid = start_session(wt, "late", workstream_id=ws["id"], role="lead")
    cleanup = close_lc.PendingCleanup(
        handler="sessions",
        record=ws,
        repo="acme/widget",
        base_worktree=str(wt.parent),
        branch=BRANCH,
        head=git_adapter.head_sha(wt, f"refs/heads/{BRANCH}"),
        outcome="finished",
    )
    close_lc.mark_pending(ws["id"], cleanup, repo="acme/widget", env=ENV)

    close_lc.close_pending_entry(
        ws["id"], cleanup.to_dict(), running_check=lambda rec: session_lc.NOT_RUNNING, env=ENV
    )
    assert query.read_index(ws["id"]) is None and query.read_session(sid) is None


def test_worktree_remove_cleanup_rechecks_the_checkout_before_reusing_a_pending_outcome(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    real = close_lc.remove_then_complete
    interrupted = True

    def interrupt(*args: Any, **kwargs: Any) -> Any:
        if interrupted:
            kwargs["prepare"]()
            raise ValueError("interrupted before removal")
        return real(*args, **kwargs)

    monkeypatch.setattr(close_lc, "remove_then_complete", interrupt)
    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 1
    assert query.read_index(ws["id"])["cleanup"]["outcome"] == "finished"

    git(wt, "commit", "-q", "--allow-empty", "-m", "after the pending close")
    stub_landing(monkeypatch, merged="no", head_matches="ahead", local_commits_in_base="no")
    interrupted = False
    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 0
    [closed] = telemetry_events(state_root, "workstream.closed")
    assert closed["outcome"] == "dropped"


def test_remove_cleanup_records_the_refreshed_pr_snapshot_it_closed_with(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    make_workstream(wt)

    assert cli.main(["worktree", "remove", BRANCH, "--cleanup", "--dir", str(repo)]) == 0
    [closed] = telemetry_events(state_root, "workstream.closed")
    assert closed["pr_state"] == "refreshed"
    assert [(pr["number"], pr["state"]) for pr in closed["prs"]] == [(35, "merged")]


def test_drop_closes_a_pending_finish_cleanups_kept_sessions(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt, tickets=[{"provider": "github", "id": "7"}])
    sid = start_session(wt, "kept", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Stale?", env=ENV)
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})
    real = probes.delete_branch_at
    attempts = 0

    def fail_once(cwd: str | Path, branch: str, tip: str) -> str:
        nonlocal attempts
        attempts += 1
        return "branch busy" if attempts == 1 else real(cwd, branch, tip)

    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", fail_once)
    monkeypatch.setattr(git_adapter, "remote_branch_present", lambda *_, **__: False)
    assert cli.main(["finish", "--tool", "claude", "--dir", str(wt)]) == 3
    pending = query.read_index(ws["id"])
    assert pending is not None and pending["cleanup"]["handler"] == "finish"
    assert pending["cleanup"]["kept"] == [sid]
    capsys.readouterr()

    assert cli.main(["drop", ws["id"], "--unattended", "--dir", str(repo)]) != 0
    shown = capsys.readouterr()
    match = re.search(r"--confirm ([0-9a-f]{12})", shown.out + shown.err)
    assert match and sid in shown.out
    assert cli.main(["drop", ws["id"], "--confirm", match[1], "--dir", str(repo)]) == 0

    assert query.read_index(ws["id"]) is None and query.read_session(sid) is None
    [destroyed] = [e for e in telemetry_events(state_root, "session.destroyed") if e["session_id"] == sid]
    assert destroyed["workstream_id"] == ws["id"]
    assert destroyed["tickets"] == [{"provider": "github", "id": "7"}]


def test_drop_of_a_linked_session_started_in_a_subdirectory_keeps_workstream_context(
    state_root: Path, wt_with_ticket: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    wt, ws = wt_with_ticket
    sub = wt / "sub"
    sub.mkdir()
    sid = session_lc.start(
        AgentSessionFacts(tool="claude", native_id="sub", cwd=str(sub)),
        env=ENV,
        declaration={"workstream_id": ws["id"], "role": "helper"},
    ).record["id"]
    stub_sessions(monkeypatch, {sid: session_lc.NOT_RUNNING})

    assert cli.main(["drop", sid, "--unattended", "--dir", str(wt)]) != 0
    shown = capsys.readouterr()
    match = re.search(r"--confirm ([0-9a-f]{12})", shown.out + shown.err)
    assert match
    assert cli.main(["drop", sid, "--confirm", match[1], "--dir", str(wt)]) == 0

    [destroyed] = telemetry_events(state_root, "session.destroyed")
    assert destroyed["workstream_id"] == ws["id"]
    assert destroyed["tickets"] == [{"provider": "github", "id": "7"}]
