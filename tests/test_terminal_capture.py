"""A session records the terminal it runs in only from its own environment (B9)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from fovea import cli, hook
from fovea.adapters.agent import claude, detect
from fovea.adapters.exec import CommandResult
from fovea.commands import runtime
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import session as session_lc
from fovea.record import query

CORE = "007cdf9dc2f91ae1ac551c34cf5d54d8"
ENV = {"HC_TERMINAL_ID": "t7"}


@pytest.fixture(autouse=True)
def core(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detect, "_run", lambda *a, **k: CommandResult(0, json.dumps({"core": {"id": CORE}}), ""))


def fire(event: str, tmp_path: Path, env: dict[str, str], **payload: Any) -> None:
    body = {"session_id": "c-1", "cwd": str(tmp_path), **payload}
    assert hook.main([event], stdin=io.StringIO(json.dumps(body)), os_env=env) == 0


def herdr_of(sid: str = "claude-c-1") -> dict[str, str] | None:
    record = query.read_session(sid)
    assert record is not None
    found = record.get("herdr")
    return {k: v for k, v in found.items() if k != "captured_at"} if found else None


@pytest.mark.parametrize("event", ["SessionStart", "UserPromptSubmit"])
def test_a_hook_records_the_sessions_own_terminal(state_root: Path, tmp_path: Path, event: str) -> None:
    fire(event, tmp_path, ENV)

    assert herdr_of() == {"terminal": "t7", "core_id": CORE}


@pytest.mark.parametrize("env", [{}, {"HC_TERMINAL_ID": "tower/t7"}])
def test_no_usable_terminal_id_records_nothing(state_root: Path, tmp_path: Path, env: dict[str, str]) -> None:
    fire("SessionStart", tmp_path, env)

    assert herdr_of() is None


def test_an_unreadable_core_records_nothing(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(detect, "_run", lambda *a, **k: CommandResult(1, "", "down"))

    fire("SessionStart", tmp_path, ENV)

    assert herdr_of() is None


def test_a_claude_background_worker_never_records_its_inherited_terminal(
    state_root: Path, tmp_path: Path
) -> None:
    sessions = tmp_path / "claude-config" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "1.json").write_text(json.dumps({"pid": 1, "sessionId": "c-1", "kind": "bg"}), encoding="utf-8")

    hook.main(["SessionStart"], stdin=io.StringIO(json.dumps({"session_id": "c-1", "cwd": str(tmp_path)})),
              os_env={**ENV, "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-config")})

    assert herdr_of() is None


def test_prompt_captures_only_for_the_session_in_its_environment(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(claude, "process_for_session", lambda *a, **k: None)
    monkeypatch.setenv("HC_TERMINAL_ID", "t7")
    session_lc.start(AgentSessionFacts(tool="claude", native_id="other"), env=runtime.lifecycle_env(tmp_path))

    assert cli.main(["phase", "--session", "claude-other", "--dir", str(tmp_path)]) == 0
    assert herdr_of("claude-other") is None

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "c-1")
    assert cli.main(["phase", "--dir", str(tmp_path)]) == 0
    assert herdr_of() == {"terminal": "t7", "core_id": CORE}


def test_the_launch_id_is_kept_on_the_session(state_root: Path, tmp_path: Path) -> None:
    env = runtime.lifecycle_env(tmp_path)
    result = session_lc.start(
        AgentSessionFacts(tool="claude", native_id="c-1"), env=env, declaration={"launch_id": "L1"}
    )

    assert result.record["launch_id"] == "L1"
