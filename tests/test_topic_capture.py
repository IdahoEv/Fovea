"""Talk and iterate record their topic as the session's goal."""

from __future__ import annotations

from pathlib import Path

import pytest

from fovea import cli
from fovea.adapters.launcher import claude as claude_launcher
from fovea.contracts import AgentSessionFacts, LaunchResult
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query


def _facts(native_id: str, repo: Path, **kw: str) -> AgentSessionFacts:
    return AgentSessionFacts(tool="claude", native_id=native_id, cwd=str(repo.resolve()), **kw)


@pytest.fixture
def env(state_root: Path) -> LifecycleEnv:
    return LifecycleEnv(state_root=state_root)


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> None:
    result = LaunchResult(tool="claude", launched=True, launcher_name="bg", native_id="new-1")
    monkeypatch.setattr(claude_launcher, "launch", lambda _spec: result)


@pytest.mark.parametrize(
    ("argv", "goal"),
    [
        (["discuss", "Diagnose  Pane Rows"], "Diagnose Pane Rows"),
        (["iterate", "tighten the panel spacing"], "tighten the panel spacing"),
    ],
)
def test_a_launched_session_records_its_topic(
    argv: list[str], goal: str, repo: Path, env: LifecycleEnv, spawned: None
) -> None:
    assert cli.main([*argv, "--launcher", "bg", "--force", "--dir", str(repo)]) == 0
    record = query.read_session("claude-new-1", env.state_root)
    assert record is not None
    assert (record["goal"], record["goal_source"]) == (goal, "launcher")


@pytest.mark.parametrize(
    ("argv", "goal"),
    [
        (["discuss", "diagnose pane rows"], "diagnose pane rows"),
        (["iterate", "tighten the panel spacing"], "tighten the panel spacing"),
    ],
)
def test_a_session_taking_the_role_in_place_records_its_topic(
    argv: list[str], goal: str, repo: Path, env: LifecycleEnv
) -> None:
    session_lc.start(_facts("here", repo), env=env)
    assert cli.main([*argv, "--session", "claude-here", "--dir", str(repo)]) == 0
    record = query.read_session("claude-here", env.state_root)
    assert record is not None
    assert (record["goal"], record["goal_source"]) == (goal, "user")


def test_iterate_with_only_a_slug_has_no_topic(repo: Path, env: LifecycleEnv) -> None:
    session_lc.start(_facts("here", repo), env=env)
    assert cli.main(["iterate", "--slug", "spacing", "--session", "claude-here", "--dir", str(repo)]) == 0
    assert "goal" not in (query.read_session("claude-here", env.state_root) or {})


def test_the_topic_survives_clear_and_goes_when_the_session_governs(repo: Path, env: LifecycleEnv) -> None:
    session_lc.start(
        _facts("old", repo), env=env,
        declaration={"purpose": "talk", "purpose_source": "launcher", "goal": "topic", "goal_source": "launcher"},
    )
    session_lc.start_after_clear(_facts("new", repo, previous_native_id="old"), env=env)
    assert (query.read_session("claude-new", env.state_root) or {}).get("goal") == "topic"
    session_lc.set_purpose("claude-new", "governor", source="user", env=env)
    assert "goal" not in (query.read_session("claude-new", env.state_root) or {})
