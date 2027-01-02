"""`fovea finish`: refusals before records close, ticket close, partial removal, and the calling session's shutdown."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from conftest import git, stub_landing
from fovea import cli
from fovea.adapters.worktree import git as git_adapter
from fovea.contracts import AgentSessionFacts, StopResult, TicketFact
from fovea.lifecycle import attention
from fovea.lifecycle import park as park_lc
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


def finish(worktree: Path, *extra: str) -> int:
    return cli.main(["finish", "--tool", "claude", "--dir", str(worktree), *extra])


def record_kept(worktree: Path) -> bool:
    return paths.workstream_path(worktree).is_file()


@pytest.mark.parametrize(
    ("overrides", "verdict", "named"),
    [
        ({"pr": None}, "no-pr", "no pull request"),
        ({"merged": "no", "pr_open_other": (41,)}, "not-merged", "has not merged"),
        ({"head_matches": "ahead", "local_commits_in_base": "no"}, "local-commits", "unpushed local commits"),
    ],
)
def test_unmerged_or_unpushed_work_is_refused_before_anything_changes(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    overrides: dict[str, object], verdict: str, named: str,
) -> None:
    stub_landing(monkeypatch, **overrides)

    assert finish(ws) == 2

    out = capsys.readouterr().out
    assert f"stopped={verdict}" in out and named in out
    assert record_kept(ws) and ws.is_dir() and git_adapter.branch_exists(ws, BRANCH)


def test_unpushed_commits_are_named_in_the_refusal(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (ws / "work.txt").write_text("x\n", encoding="utf-8")
    git(ws, "add", ".")
    git(ws, "commit", "-q", "-m", "local only change")
    stub_landing(monkeypatch, head_matches="ahead", local_commits_in_base="no")

    assert finish(ws) == 2

    assert "local only change" in capsys.readouterr().out


def test_a_merge_that_cannot_be_proven_is_handed_back(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch, merged="no", merge_commit_landed="unknown")

    assert finish(ws) == 3

    assert "handoff=squash-merged" in capsys.readouterr().out
    assert record_kept(ws) and ws.is_dir()


def test_dirty_work_is_refused_with_the_paths_named(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    (ws / "notes.txt").write_text("keep\n", encoding="utf-8")

    assert finish(ws) == 4

    assert "notes.txt" in capsys.readouterr().out
    assert record_kept(ws) and ws.is_dir()


def test_a_clean_finish_removes_the_worktree_and_branch_and_closes_the_record(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    state_dir = paths.worktree_state_dir(ws)
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "review-report.json").write_text("{}", encoding="utf-8")

    assert finish(ws) == 0

    out = capsys.readouterr().out
    assert "worktree removed" in out and "branch deleted" in out
    assert not ws.exists() and not git_adapter.branch_exists(repo, BRANCH)
    assert query.read_workstream(ws) is None
    assert not state_dir.exists()


def test_a_failed_base_pull_hands_off_before_closing_the_record(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    monkeypatch.setattr("fovea.adapters.worktree.landing.pull_ff_only", lambda cwd, base: "not fast-forward")

    assert finish(ws) == 3

    out = capsys.readouterr().out
    assert "handoff=needs-pull" in out and "not fast-forward" in out
    assert record_kept(ws) and ws.is_dir()


def test_a_branch_that_cannot_be_deleted_is_reported_after_the_worktree_goes(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", lambda cwd, branch, tip: "ref is locked")

    assert finish(ws) == 3

    out = capsys.readouterr().out
    assert "handoff=remove-failed" in out and "ref is locked" in out
    assert "done=pull,record,worktree removed" in out
    assert not ws.exists() and git_adapter.branch_exists(repo, BRANCH)


def test_a_worktree_git_refuses_to_remove_is_handed_back_with_the_record_kept(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)

    def refuse(cwd: object, path: object, *, force: bool = False) -> None:
        raise git_adapter.GitError("git worktree remove failed: busy")

    monkeypatch.setattr("fovea.adapters.worktree.git.remove_worktree", refuse)

    assert finish(ws) == 3

    out = capsys.readouterr().out
    assert "handoff=remove-failed" in out and "done=pull,record" in out
    assert ws.is_dir() and record_kept(ws)


def test_a_workstream_recorded_for_another_branch_is_refused_before_any_change(
    ws: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workstream_lc.update(ws, lambda rec: {**rec, "branch": "Is8-other"}, env=ENV)

    assert finish(ws) == 1

    assert "Is8-other" in capsys.readouterr().err and record_kept(ws) and ws.is_dir()


def tracked(monkeypatch: pytest.MonkeyPatch, ws: Path, provider: str, state: str, body: str = "") -> list[str]:
    workstream_lc.update(ws, lambda rec: {**rec, "tickets": [{"provider": provider, "id": "7"}]}, env=ENV)
    closed: list[str] = []
    monkeypatch.setattr(
        "fovea.adapters.tracker.github.fetch", lambda repo, number, **_: TicketFact("github", number, state=state)
    )
    monkeypatch.setattr("fovea.adapters.tracker.github.close_issue", lambda repo, number, comment, **_: closed.append(comment))
    monkeypatch.setattr("fovea.adapters.forge.github.pr_body", lambda repo, number, **_: body)
    monkeypatch.setattr("fovea.adapters.worktree.git.repo_slug", lambda cwd, remote="origin": "acme/widget")
    return closed


def test_an_open_github_ticket_the_pr_closes_is_closed_with_a_comment(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    closed = tracked(monkeypatch, ws, "github", "open", body="Closes #7")

    assert finish(ws) == 0

    assert closed == ["Landed in " + "a" * 40 + " (PR #35)."]
    assert "#7 closed" in capsys.readouterr().out


def test_an_open_github_ticket_the_pr_does_not_close_is_left_open(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    closed = tracked(monkeypatch, ws, "github", "open", body="Refs #7")

    assert finish(ws) == 3

    assert "handoff=unclaimed-ticket" in capsys.readouterr().out
    assert closed == [] and record_kept(ws) and ws.is_dir()


def test_a_shortcut_ticket_is_handed_off_until_rerun_with_ticket_closed(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    tracked(monkeypatch, ws, "shortcut", "open")

    assert finish(ws) == 3
    assert "handoff=shortcut" in capsys.readouterr().out
    assert record_kept(ws)

    assert finish(ws, "--ticket-closed") == 0
    assert not ws.exists()


def start_caller(ws: Path, tool: str, native_id: str) -> str:
    record = query.read_workstream(ws)
    assert record is not None
    session_lc.start(
        AgentSessionFacts(tool=tool, native_id=native_id, cwd=str(ws)),
        env=ENV,
        declaration={"workstream_id": record.record["id"], "purpose_source": "launcher", "role": "lead"},
    )
    return f"{tool}-{native_id}"


def test_the_calling_claude_session_is_shut_down_by_its_recorded_native_id(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    shutdowns = stub_landing(monkeypatch)
    sid = start_caller(ws, "claude", "spare-9f3")
    sessions = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "spare-9f3"}), encoding="utf-8")

    assert cli.main(["finish", "--session", sid, "--dir", str(ws)]) == 0

    assert shutdowns == ["spare-9f3"]
    assert f"shutdown: {sid} scheduled" in capsys.readouterr().out


def test_another_running_session_blocks_removal_before_anything_changes(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    caller = start_caller(ws, "claude", "caller-1")
    other = start_caller(ws, "claude", "other-1")
    monkeypatch.setattr(
        "fovea.commands.runtime.running_check", lambda caller="": lambda rec: session_lc.RUNNING
    )

    assert cli.main(["finish", "--session", caller, "--dir", str(ws)]) == 3

    out = capsys.readouterr().out
    assert "handoff=sessions-running" in out and other in out and "done=\n" in out
    assert record_kept(ws) and ws.is_dir()


def test_a_calling_session_that_cannot_be_shut_down_is_reported(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    monkeypatch.setattr(
        "fovea.adapters.agent.claude.schedule_shutdown", lambda native_id, **_: StopResult(stopped=False, detail="spawn_failed")
    )
    sid = start_caller(ws, "claude", "me")

    assert cli.main(["finish", "--session", sid, "--dir", str(ws)]) == 0

    assert f"not shut down: {sid} (spawn failed)" in capsys.readouterr().out


def test_a_calling_opencode_session_is_left_running_and_named_for_removal(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    sid = start_caller(ws, "opencode", "ses_abc")

    assert cli.main(["finish", "--session", sid, "--dir", str(ws)]) == 0

    out = capsys.readouterr().out
    assert f"not shut down: {sid} (shared server)" in out and "opencode session delete ses_abc" in out


def test_a_locked_checkout_is_removed_by_the_callers_shutdown_then_the_branch_goes(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    sid = start_caller(ws, "claude", "me")
    calls: list[dict[str, object]] = []
    monkeypatch.setattr("fovea.adapters.worktree.landing.locked_paths", lambda cwd: {str(ws)})
    monkeypatch.setattr(
        "fovea.adapters.agent.claude.schedule_shutdown",
        lambda native_id, **kw: calls.append({"native_id": native_id, **kw}) or StopResult(stopped=True),
    )

    assert cli.main(["finish", "--session", sid, "--dir", str(ws)]) == 0

    [call] = calls
    assert call["native_id"] == "me" and "--cleanup" in call["then"]  # type: ignore[operator]
    assert ws.is_dir() and git_adapter.branch_exists(ws, BRANCH)


def test_a_locked_checkout_without_a_calling_session_is_handed_back(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    monkeypatch.setattr("fovea.adapters.worktree.landing.locked_paths", lambda cwd: {str(ws)})

    assert finish(ws) == 3

    assert "handoff=locked" in capsys.readouterr().out


def test_a_locked_checkout_whose_caller_tool_cannot_be_shut_down_is_handed_back(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    sid = start_caller(ws, "other", "x1")
    monkeypatch.setattr("fovea.adapters.worktree.landing.locked_paths", lambda cwd: {str(ws)})

    assert cli.main(["finish", "--session", sid, "--dir", str(ws)]) == 3

    assert "handoff=locked" in capsys.readouterr().out


def test_a_locked_checkout_with_an_opencode_caller_is_handed_back_before_anything_changes(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    sid = start_caller(ws, "opencode", "ses_abc")
    monkeypatch.setattr("fovea.adapters.worktree.landing.locked_paths", lambda cwd: {str(ws)})

    assert cli.main(["finish", "--session", sid, "--dir", str(ws)]) == 3

    out = capsys.readouterr().out
    assert "handoff=locked" in out and "done=\n" in out


def test_an_unlinked_calling_session_inside_the_worktree_is_shut_down_not_treated_as_another_session(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutdowns = stub_landing(monkeypatch)
    session_lc.start(AgentSessionFacts(tool="claude", native_id="loose-1", cwd=str(ws)), env=ENV)
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": lambda rec: session_lc.RUNNING)

    assert cli.main(["finish", "--session", "claude-loose-1", "--dir", str(ws)]) == 0

    assert shutdowns == ["loose-1"]


def test_an_unlinked_session_inside_the_worktree_blocks_removal(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    caller = start_caller(ws, "claude", "caller-1")
    session_lc.start(AgentSessionFacts(tool="claude", native_id="stray-1", cwd=str(ws)), env=ENV)
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": lambda rec: session_lc.UNKNOWN)

    assert cli.main(["finish", "--session", caller, "--dir", str(ws)]) == 3

    out = capsys.readouterr().out
    assert "handoff=sessions-running" in out and "claude-stray-1" in out


def link(ws: Path, tool: str, native_id: str) -> str:
    record = query.read_workstream(ws)
    assert record is not None
    session_lc.start(
        AgentSessionFacts(tool=tool, native_id=native_id, cwd=str(ws)),
        env=ENV,
        declaration={"workstream_id": record.record["id"], "purpose_source": "launcher", "role": "helper"},
    )
    return f"{tool}-{native_id}"


def test_finish_destroys_linked_sessions_whose_state_is_unknown(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    lead = start_caller(ws, "opencode", "ses_lead")
    helper = link(ws, "opencode", "ses_helper")
    printed = link(ws, "claude", "print-1")
    caller = link(ws, "opencode", "ses_caller")
    asking = link(ws, "opencode", "ses_asking")
    attention.raise_session(asking, cause="question", request="Which DB?", env=ENV)
    monkeypatch.setattr(
        "fovea.commands.runtime.running_check",
        lambda mine="": lambda rec: session_lc.RUNNING if rec["id"] == mine else session_lc.UNKNOWN,
    )

    assert cli.main(["finish", "--session", caller, "--dir", str(ws)]) == 0

    out = capsys.readouterr().out
    assert [query.read_session(sid) for sid in (lead, helper, printed)] == [None, None, None]
    for sid, native in ((caller, "ses_caller"), (asking, "ses_asking")):
        assert query.read_session(sid) is not None
        assert out.count(f"fovea dismiss {sid}") == 1 and f"opencode session delete {native}" in out
    assert out.count("The workstream is finalized. This session is safe to close.") == 2
    assert f"fovea dismiss {helper}" not in out


def test_a_handoff_after_the_record_closes_still_names_how_to_remove_kept_records(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_landing(monkeypatch)
    monkeypatch.setattr("fovea.adapters.worktree.landing.delete_branch_at", lambda cwd, branch, tip: "ref is locked")
    asking = link(ws, "opencode", "ses_asking")
    attention.raise_session(asking, cause="question", request="Which DB?", env=ENV)
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda mine="": lambda rec: session_lc.UNKNOWN)

    assert finish(ws) == 3

    out = capsys.readouterr().out
    assert "handoff=remove-failed" in out and f"fovea dismiss {asking}" in out


def test_releasing_sessions_by_hand_does_not_announce_a_finalized_workstream(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    helper = link(ws, "opencode", "ses_busy")
    record = query.read_workstream(ws)
    assert record is not None
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda mine="": lambda rec: session_lc.RUNNING)

    assert cli.main(["session", "release", "--workstream", record.record["id"], "--dir", str(ws)]) == 0

    out = capsys.readouterr().out
    assert f"unlinked: {helper}" in out and "finalized" not in out


def test_a_parked_workstream_finishes(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    park_lc.park(ws, env=ENV)
    stub_landing(monkeypatch)

    assert finish(ws) == 0

    assert not ws.exists() and query.read_workstream(ws) is None
