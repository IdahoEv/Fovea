"""Claude hook replies carry the workstream's current templated name as `sessionTitle` (ADR-0009 phase-display)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from fovea import cli, hook
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv


def run_hook(
    event: str, payload: dict[str, Any], capsys: pytest.CaptureFixture[str], *tool: str
) -> str:
    rc = hook.main([event, *tool], stdin=io.StringIO(json.dumps(payload)), os_env=dict(os.environ))
    assert rc == 0
    return capsys.readouterr().out


def title_of(out: str, event: str | None = None) -> str | None:
    if not out:
        return None
    reply = json.loads(out)["hookSpecificOutput"]
    if event:
        assert reply["hookEventName"] == event
    return reply.get("sessionTitle")


@pytest.fixture
def linked(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    ws = workstream_lc.create(
        worktree,
        slug="add widget",
        tickets=[{"provider": "github", "id": "7"}],
        branch="Is7-add-widget",
        origin="ticket",
        env=LifecycleEnv(),
    )
    session_lc.prepare_launch(
        worktree,
        tool="claude",
        workstream_id=ws["id"],
        role="lead",
        purpose="implement",
        env=LifecycleEnv(),
    )
    base = {"session_id": "c1", "cwd": str(worktree)}
    run_hook("SessionStart", {**base, "source": "startup"}, capsys)
    return ws, base


def phase(worktree: Path, *argv: str) -> None:
    assert cli.main(["phase", *argv, "--session", "claude-c1", "--dir", str(worktree)]) == 0


def test_stop_hook_title_follows_stage(
    linked: Any, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, base = linked
    assert title_of(run_hook("Stop", base, capsys), "Stop") == "[PLAN] Is7 add widget"
    phase(worktree, "WIP")
    capsys.readouterr()
    assert title_of(run_hook("Stop", base, capsys)) == "[WIP] Is7 add widget"


def test_user_prompt_submit_title_shows_review_tags(
    linked: Any, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, base = linked
    phase(worktree, "--plan-reviews")
    phase(worktree, "REVIEW")
    phase(worktree, "--review", "local", "1")
    capsys.readouterr()
    assert title_of(run_hook("UserPromptSubmit", base, capsys), "UserPromptSubmit") == "[L1 G-] Is7 add widget"


def test_title_shows_attention_marker(
    linked: Any, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, base = linked
    phase(worktree, "--attn", "--request", "ok?")
    capsys.readouterr()
    assert title_of(run_hook("Stop", base, capsys)).startswith("[!]")  # type: ignore[union-attr]


def test_prompt_submit_clears_attention_before_title(
    linked: Any, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, base = linked
    phase(worktree, "--attn", "--request", "ok?")
    capsys.readouterr()
    assert not title_of(run_hook("UserPromptSubmit", base, capsys)).startswith("[!]")  # type: ignore[union-attr]


def test_session_without_workstream_gets_no_title(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = run_hook("Stop", {"session_id": "loose", "cwd": str(worktree)}, capsys)
    assert out == ""


def test_other_tools_get_no_title(linked: Any, capsys: pytest.CaptureFixture[str]) -> None:
    _, base = linked
    out = run_hook("Stop", {"session_id": "x", "cwd": base["cwd"]}, capsys, "--tool", "codex")
    assert out == ""
