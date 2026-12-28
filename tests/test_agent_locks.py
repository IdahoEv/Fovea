"""One lock-holder lookup per command, and joins limited to the agent being asked about."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters.agent import agy, claude, codex
from fovea.adapters.exec import CommandResult
from fovea.adapters.ui import herdr
from fovea.adapters.worktree import git
from fovea.commands.agent_locks import AgentLocks
from test_terminals import NOW, SID, FakeHc, hc, output, terminal

__all__ = ["hc"]

CODEX, AGY = "thread-1", "conversation-1"


class Lookups:
    """Stands in for `lsof`, which needs another live process to find."""

    def __init__(self) -> None:
        self.holders: dict[str, list[int]] | None = {CODEX: [51], AGY: [61]}
        self.asked: list[set[str]] = []

    def __call__(self, paths: Any, *_: Any, **__: Any) -> dict[Path, list[int]] | None:
        wanted = list(paths)
        self.asked.append({p.stem for p in wanted})
        return None if self.holders is None else {p: self.holders.get(p.stem, []) for p in wanted}


@pytest.fixture
def lookups(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Lookups]:
    """A live Codex thread and a live agy conversation, both holding their locks."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    agy_lock = agy.presence_lock(AGY, None)
    assert agy_lock is not None
    open_locks = []
    for path in (codex.lock_path(CODEX, codex.config_dir()), agy_lock):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        open_locks.append(fd)
    fake = Lookups()
    monkeypatch.setattr(codex, "holder_pids_many", fake)
    monkeypatch.setattr(codex, "is_per_thread_process", lambda pid, run=None: True)
    yield fake
    for fd in open_locks:
        os.close(fd)


def session(tool: str, native: str, cwd: Path) -> dict[str, Any]:
    return {"schema_version": 0, "id": f"{tool}-{native}", "tool": tool, "native_id": native, "state": "open",
            "cwd": str(cwd), "repo": "acme/widget", "started_at": NOW, "updated_at": NOW}


def save(state_root: Path, record: dict[str, Any]) -> None:
    (state_root / "sessions" / f"{record['id']}.json").write_text(json.dumps(record), encoding="utf-8")


@pytest.fixture
def agents(hc: FakeHc, lookups: Lookups, state_root: Path, repo: Path) -> FakeHc:
    """The Claude session in `t1`, plus a Codex one in `t2`, an agy one in `t3` and a shell in `t4`."""
    save(state_root, session("codex", CODEX, repo))
    save(state_root, session("agy", AGY, repo))
    for address, argv, pid in (("t2", "codex", 51), ("t3", "agy", 61), ("t4", "zsh", 71)):
        foreground = {"argv": [argv], "name": argv, "pid": pid, "cwd": str(repo)}
        hc.terminals[address] = terminal(address, foreground=foreground)
    return hc


@pytest.fixture
def hc_calls(agents: FakeHc, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        calls.append(argv[1:])
        return agents(argv, **kwargs)

    monkeypatch.setattr(herdr, "_run", run)
    return calls


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every program started, other than the faked `hc` and lock lookup."""
    started: list[str] = []
    real = subprocess.run

    def run(argv: list[str], *args: Any, **kwargs: Any) -> Any:
        started.append(argv[0])
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    return started


def test_the_first_question_looks_up_every_held_lock(lookups: Lookups, tmp_path: Path) -> None:
    locks = AgentLocks([session("codex", CODEX, tmp_path), session("agy", AGY, tmp_path)])

    assert locks.codex()[CODEX] == codex.Liveness(codex.RUNNING, pid=51)
    assert locks.agy_pids(AGY) == frozenset({61})
    assert locks.agy_pids("never-started") is None
    assert lookups.asked == [{CODEX, AGY}]


def test_a_lock_not_announced_at_construction_is_still_looked_up(lookups: Lookups, tmp_path: Path) -> None:
    locks = AgentLocks()

    assert locks.codex()[CODEX] == codex.Liveness(codex.RUNNING, pid=51)
    assert locks.agy_pids(AGY) == frozenset({61})


def test_a_failed_lookup_leaves_agents_running_without_a_pid(lookups: Lookups, tmp_path: Path) -> None:
    lookups.holders = None
    locks = AgentLocks([session("agy", AGY, tmp_path)])

    assert locks.codex()[CODEX] == codex.Liveness(codex.RUNNING)
    assert locks.agy_pids(AGY) == frozenset()


@pytest.mark.parametrize("command", [("list", "--json"), ("panel", "--no-refresh"), ("snapshot", "--host-json")])
def test_one_lookup_serves_running_checks_and_joins(
    agents: FakeHc, lookups: Lookups, capsys: pytest.CaptureFixture[str], command: tuple[str, ...]
) -> None:
    output(capsys, *command)

    assert lookups.asked == [{CODEX, AGY}]


def test_every_agent_still_joins_its_own_terminal(agents: FakeHc, capsys: pytest.CaptureFixture[str]) -> None:
    joins = output(capsys, "snapshot", "--host-json")["joins"]

    assert {j["session_id"]: j["terminal"] for j in joins} == {
        SID: "t1", f"codex-{CODEX}": "t2", f"agy-{AGY}": "t3",
    }


@pytest.mark.parametrize(("address", "extra"), [("t1", {"blank": True}), ("t4", {}), ("t5", {})])
def test_a_terminal_without_a_footer_costs_one_hc_call(
    agents: FakeHc, hc_calls: list[list[str]], lookups: Lookups, commands: list[str],
    capsys: pytest.CaptureFixture[str], address: str, extra: dict[str, bool],
) -> None:
    agents.terminals["t5"] = terminal("t5", state="finished")

    assert output(capsys, "footer", "--terminal", address) == {"session_id": "", "lines": [], **extra}
    assert [c[:2] for c in hc_calls] == [["get", address]]
    assert lookups.asked == [] and commands == []


def test_a_joined_footer_reads_settings_without_git(
    agents: FakeHc, commands: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str]
) -> None:
    user = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text("ui:\n  herdr:\n    codex-statusline: both\n", encoding="utf-8")
    monkeypatch.setattr(git, "tree_sync", lambda worktree: None)

    found = output(capsys, "footer", "--terminal", "t2")

    assert found["session_id"] == f"codex-{CODEX}" and found["lines"]
    assert not {"git", "opencode"} & set(commands)


def test_jump_reads_only_the_sessions_own_agent(
    agents: FakeHc, lookups: Lookups, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unexpected(*_: Any, **__: Any) -> Any:
        raise AssertionError("read another agent's sessions")

    monkeypatch.setattr(claude, "running_state", unexpected)
    monkeypatch.setattr(claude, "process_files", unexpected)

    assert output(capsys, "jump", f"codex-{CODEX}", "--json")["terminal"] == "t2"
    assert len(lookups.asked) == 1


def test_jump_still_refuses_two_terminals_of_the_same_agent(
    agents: FakeHc, lookups: Lookups, state_root: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lookups.holders = {CODEX: [51], AGY: [61, 62]}
    foreground = {"argv": ["agy"], "name": "agy", "pid": 62, "cwd": str(repo)}
    agents.terminals["t6"] = terminal("t6", foreground=foreground)

    assert output(capsys, "jump", f"agy-{AGY}", "--json")["terminal"] == ""
