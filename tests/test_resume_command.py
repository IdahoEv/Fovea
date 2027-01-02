"""`fovea resume` over records, with the agent's process faked."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.adapters import exec as ex
from fovea.adapters.agent import claude
from fovea.adapters.exec import CommandResult
from fovea.adapters.ui import herdr
from fovea.commands import resume
from test_panel_commands import REMOTE, Tower, tower
from test_terminals import NATIVE, SID, FakeHc, hc

__all__ = ["hc", "tower"]


@dataclass
class Agent:
    code: int = 0
    calls: list[tuple[list[str], str]] = field(default_factory=list)

    def __call__(self, argv: list[str], *, cwd: str | None = None) -> int:
        self.calls.append((argv, cwd or ""))
        return self.code


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch) -> Agent:
    fake = Agent()
    monkeypatch.setattr(ex, "interactive", fake)
    monkeypatch.setattr(resume, "_at_terminal", lambda: True)
    return fake


@pytest.fixture
def record(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """One session on a host without herdr."""
    monkeypatch.setattr(claude, "running_state", lambda *a, **k: "not_running")
    (state_root / "sessions").mkdir(parents=True)
    data = {"schema_version": 0, "id": SID, "tool": "claude", "native_id": NATIVE, "state": "open",
            "cwd": str(tmp_path), "started_at": "2026-12-16T10:00:00Z", "updated_at": "2026-12-16T10:00:00Z"}
    (state_root / "sessions" / f"{SID}.json").write_text(json.dumps(data), encoding="utf-8")
    yield


def state(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setattr(claude, "running_state", lambda *a, **k: value)


def test_resume_runs_the_agent_in_the_sessions_folder_without_herdr(
    record: None, agent: Agent, tmp_path: Path
) -> None:
    assert cli.main(["resume", SID]) == 0
    assert agent.calls == [(["claude", "--resume", NATIVE], str(tmp_path))]


def test_a_running_session_is_not_resumed(
    record: None, agent: Agent, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state(monkeypatch, "running")

    assert cli.main(["resume", SID]) == 1
    assert not agent.calls
    err = capsys.readouterr().err
    assert "second copy" in err and f"claude --resume {NATIVE}" in err


def edit(state_root: Path, **changes: str) -> None:
    path = state_root / "sessions" / f"{SID}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **changes}), encoding="utf-8")


def test_an_ended_record_that_is_running_again_is_not_resumed(
    record: None, agent: Agent, state_root: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    edit(state_root, state="ended")
    state(monkeypatch, "running")

    assert cli.main(["resume", SID]) == 1
    assert not agent.calls
    err = capsys.readouterr().err
    assert "second copy" in err and "has ended" not in err


def test_an_ended_record_the_agent_has_removed_is_not_resumed(
    record: None, agent: Agent, state_root: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    edit(state_root, state="ended", tool="opencode")
    monkeypatch.setattr("fovea.commands.runtime.OpenCodeProbe.running_state", lambda *a, **k: "removed")

    assert cli.main(["resume", SID]) == 1
    assert not agent.calls
    assert "no longer has this session" in capsys.readouterr().err


@pytest.mark.parametrize(("answer", "runs"), [("y", 1), ("", 0), ("n", 0)])
def test_an_unknown_state_resumes_only_when_confirmed(
    record: None, agent: Agent, monkeypatch: pytest.MonkeyPatch, answer: str, runs: int
) -> None:
    state(monkeypatch, "unknown")
    monkeypatch.setattr("builtins.input", lambda *_: answer)

    cli.main(["resume", SID])

    assert len(agent.calls) == runs


@pytest.mark.parametrize("unattended", ["no terminal", "called by an agent"])
def test_an_unattended_caller_is_not_asked(
    record: None, agent: Agent, monkeypatch: pytest.MonkeyPatch, unattended: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state(monkeypatch, "unknown")
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("asked"))
    if unattended == "no terminal":
        monkeypatch.setattr(resume, "_at_terminal", lambda: False)
    else:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "caller")
        monkeypatch.setenv("CLAUDECODE", "1")

    assert cli.main(["resume", SID]) == 1
    assert not agent.calls and f"claude --resume {NATIVE}" in capsys.readouterr().err


@pytest.mark.parametrize(
    "marker", ["CLAUDECODE", "OPENCODE", "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID", "FOVEA_REVIEW_RUNNER"]
)
def test_an_agent_without_a_session_id_is_not_asked(
    record: None, agent: Agent, monkeypatch: pytest.MonkeyPatch, marker: str
) -> None:
    state(monkeypatch, "unknown")
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("asked"))
    monkeypatch.setenv(marker, "1")

    assert cli.main(["resume", SID]) == 1
    assert not agent.calls


def interrupting(error: type[BaseException]) -> Any:
    def ask(*_: object) -> str:
        raise error

    return ask


@pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
def test_leaving_the_prompt_declines(
    record: None, agent: Agent, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    error: type[BaseException],
) -> None:
    state(monkeypatch, "unknown")
    monkeypatch.setattr("builtins.input", interrupting(error))

    assert cli.main(["resume", SID, "--hold"]) == 1
    assert not agent.calls
    err = capsys.readouterr().err
    assert "not resumed" in err and f"claude --resume {NATIVE}" in err


@pytest.mark.parametrize("failure", [2, FileNotFoundError("claude")])
def test_a_failed_resume_says_why_and_how_to_do_it_by_hand(
    record: None, agent: Agent, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    failure: Any,
) -> None:
    if isinstance(failure, int):
        agent.code = failure
    else:
        def absent(*_: object, **__: object) -> int:
            raise failure

        monkeypatch.setattr(ex, "interactive", absent)

    assert cli.main(["resume", SID]) == 1
    err = capsys.readouterr().err
    assert "resume failed" in err and f"claude --resume {NATIVE}" in err


def test_a_live_terminal_is_attached_instead(hc: FakeHc, agent: Agent) -> None:
    assert cli.main(["resume", SID]) == 0
    assert agent.calls[0][0] == ["hc", "attach", "t1"]


def test_hold_keeps_the_tab_open_after_a_refusal(
    record: None, agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    state(monkeypatch, "running")
    asked: list[str] = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "")

    cli.main(["resume", SID, "--hold"])

    assert len(asked) == 1


def test_the_agent_keeps_the_herdr_identity_but_not_the_callers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HC_TERMINAL_ID", "t5")
    monkeypatch.setenv("CLAUDECODE", "1")

    env = ex.env_at("/w", keep_terminal=True)

    assert env["HC_TERMINAL_ID"] == "t5" and "CLAUDECODE" not in env and env["PWD"] == "/w"


@pytest.mark.parametrize(("running", "resumable"), [("not_running", "yes"), ("unknown", "yes"), ("running", "")])
def test_jump_says_whether_the_row_can_be_resumed(
    record: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], running: str, resumable: str
) -> None:
    state(monkeypatch, running)

    assert cli.main(["jump", SID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["resumable"] == resumable


@pytest.mark.parametrize("tool", ["claude", "opencode"])
def test_jump_says_why_a_row_cannot_be_resumed(
    record: None, state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], tool: str,
) -> None:
    gone = str(tmp_path / "gone")
    edit(state_root, state="ended", tool=tool, cwd=gone)
    monkeypatch.setattr("fovea.commands.runtime.OpenCodeProbe.running_state", lambda *a, **k: "unknown")

    assert cli.main(["jump", SID, "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["reason"] == f"its folder {gone} is gone"
    assert (found["argv"], found["resumable"]) == ([], "")


def resume_r2() -> int:
    """After a listing, which is what collects the other host's report."""
    assert cli.main(["panel"]) == 0
    return cli.main(["resume", "agy-r2", "--host", REMOTE[:8]])


@pytest.mark.parametrize("state_there", ["not_running", "unknown"])
def test_another_hosts_session_is_resumed_by_that_host(tower: Tower, agent: Agent, state_there: str) -> None:
    tower.state = state_there

    assert resume_r2() == 0
    [run] = tower.runs
    assert run[:2] == ["--on", "tower"] and "--bg" in run
    assert run[run.index("--") + 1 :] == ["fovea", "resume", "--hold", "--", "agy-r2"]
    assert [argv for argv, _ in agent.calls] == [["hc", "attach", "tower/t7"]]


def test_another_hosts_running_session_is_refused(
    tower: Tower, agent: Agent, capsys: pytest.CaptureFixture[str]
) -> None:
    assert resume_r2() == 1
    assert not tower.runs and not agent.calls
    assert "on tower: cd /home/e/repo && agy --conversation r2" in capsys.readouterr().err


def test_an_unreachable_host_runs_nothing(
    tower: Tower, agent: Agent, capsys: pytest.CaptureFixture[str]
) -> None:
    tower.state = "not_running"
    assert cli.main(["panel"]) == 0
    tower.up = False

    assert cli.main(["resume", "agy-r2", "--host", REMOTE[:8]]) == 1
    assert not tower.runs and not agent.calls
    err = capsys.readouterr().err
    assert "unreachable" in err and "agy --conversation r2" in err


def test_an_agent_cannot_resume_an_unchecked_session_on_another_host(
    tower: Tower, agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    tower.state = "unknown"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "caller")
    monkeypatch.setenv("CLAUDECODE", "1")

    assert resume_r2() == 1
    assert not tower.runs


def test_a_failed_attach_points_back_to_the_terminal_on_that_host(
    tower: Tower, agent: Agent, capsys: pytest.CaptureFixture[str]
) -> None:
    tower.state = "not_running"
    agent.code = 1

    assert resume_r2() == 1
    err = capsys.readouterr().err
    assert "may still be running on tower" in err and "hc attach tower/t7" in err
    assert "agy --conversation r2" not in err


def test_a_host_that_cannot_open_a_terminal_says_why(
    tower: Tower, agent: Agent, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tower.state = "not_running"

    def refusing(argv: list[str], **kwargs: Any) -> CommandResult:
        return CommandResult(1, "", "spawn_failed") if argv[1] == "run" else tower(argv, **kwargs)

    monkeypatch.setattr(herdr, "_run", refusing)

    assert resume_r2() == 1
    err = capsys.readouterr().err
    assert "spawn_failed" in err and "agy --conversation r2" in err
    assert "may have started on tower" in err and "second copy" in err
