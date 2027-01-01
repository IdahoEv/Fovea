"""`fovea takeover --here`: sessions that must not, or may not safely, be picked from the worktree."""

# Imported fixtures are redeclared as test parameters.
# ruff: noqa: F401, F811
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters.agent import agy, claude, opencode
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import session as session_lc
from fovea.record import query
from test_takeover_resolution import (
    ENV,
    claude_process,
    no_claude_background,
    record,
    snapshot_records,
    takeover,
    ws,
)


@pytest.mark.parametrize("tool", ["opencode", "agy"])
def test_unreadable_listing_never_picks_an_uncheckable_record(
    tool: str, ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record("claude", "old", worktree, ws["id"])
    record(tool, "past", worktree)
    for adapter in (opencode, agy):
        monkeypatch.setattr(adapter, "worktree_native_ids", lambda *_, **__: None)
    monkeypatch.setattr(opencode, "project_native_ids", lambda *_, **__: None)
    monkeypatch.setattr(agy, "running_state", lambda *_, **__: session_lc.UNKNOWN)
    before = snapshot_records()
    assert takeover(worktree, "--tool", tool) == 1
    err = capsys.readouterr().err
    assert "could not list" in err and "--session" in err
    assert snapshot_records() == before


def test_claude_session_ended_by_clear_is_not_a_candidate(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pid = os.getpid()
    facts = AgentSessionFacts(
        tool="claude", native_id="a", cwd=str(worktree), pid=pid, process_started_at=claude.process_start(pid)
    )
    session_lc.start(
        facts, env=ENV, declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"}
    )
    session_lc.start_after_clear(
        AgentSessionFacts(
            tool="claude", native_id="b", cwd=str(worktree), pid=pid,
            process_started_at=claude.process_start(pid), previous_native_id="a",
        ),
        env=ENV,
    )
    claude_process("b", worktree)
    before = snapshot_records()
    assert takeover(worktree, "--tool", "claude") == 0
    assert "already lead" in capsys.readouterr().out
    assert snapshot_records() == before


def test_claude_session_parked_behind_a_job_is_not_a_candidate(ws: dict[str, Any], worktree: Path) -> None:
    record("claude", "old", worktree, ws["id"])
    claude_process("terminal", worktree, parkedJobId="job-1")
    claude_process("forked", worktree, kind="bg", jobId="job-1")
    assert takeover(worktree, "--tool", "claude") == 0
    found = query.read_session("claude-forked")
    assert found is not None and found["role"] == "lead"


def test_inferred_current_lead_is_told_how_to_name_another_session(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record("claude", "me", worktree, ws["id"])
    claude_process("me", worktree)
    assert takeover(worktree, "--tool", "claude") == 0
    out = capsys.readouterr().out
    assert "already lead" in out and "--session" in out
    assert takeover(worktree, "--session", "claude-me") == 0
    assert "--session" not in capsys.readouterr().out


def test_ended_record_of_a_live_session_is_reopened_as_lead(ws: dict[str, Any], worktree: Path) -> None:
    record("claude", "old", worktree, ws["id"])
    back = record("claude", "back", worktree)
    session_lc.end(back, reason="replaced", env=ENV, destroy_unlinked=False)
    claude_process("back", worktree)
    assert takeover(worktree, "--tool", "claude") == 0
    found = query.read_session(back)
    assert found is not None
    assert (found["state"], found["role"], found.get("end_reason") or "") == ("open", "lead", "")
