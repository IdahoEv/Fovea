"""Worktree removal guards and cleanup modes for `fovea worktree remove` and `prune`."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from conftest import git, stub_landing
from fovea import cli
from fovea.adapters.worktree import git as git_adapter
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import attention
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query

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


def test_prune_cleanup_stops_and_destroys_a_recorded_workstreams_alerting_session(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    closes = spy_closes(monkeypatch)
    wt = add_worktree(repo, tmp_path / BRANCH)
    ws = make_workstream(wt)
    sid = start_session(wt, "lead", workstream_id=ws["id"], role="lead")
    attention.raise_session(sid, cause="question", request="Stale?", env=ENV)
    stub_sessions(monkeypatch, {sid: session_lc.RUNNING})

    assert cli.main(["worktree", "prune", "--cleanup", "--yes", "--dir", str(repo)]) == 0

    assert f"REMOVED {BRANCH}" in capsys.readouterr().out
    assert not wt.exists() and query.read_index(ws["id"]) is None
    assert query.read_session(sid) is None
    assert closes == [(ws["id"], "finished")]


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


def test_prune_flags_cleanup_and_force_are_mutually_exclusive(
    state_root: Path, repo: Path
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["worktree", "prune", "--cleanup", "--force", "--dir", str(repo)])
    assert exc.value.code == 2
