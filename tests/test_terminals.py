"""Terminal facts from `hc`, the join in `list` and `snapshot`, and labels on verified terminals."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.adapters.agent import claude
from fovea.adapters.agent.codex import Liveness
from fovea.adapters.exec import CommandResult
from fovea.adapters.ui import herdr
from fovea.commands import readings as usage_readings
from fovea.commands.agent_locks import AgentLocks
from fovea.ui import triage

CORE = "007cdf9dc2f91ae1ac551c34cf5d54d8"
NOW = "2026-12-16T10:00:00Z"
NATIVE = "c-1"
SID = f"claude-{NATIVE}"


def terminal(address: str = "t1", pid: int = 4242, **changes: Any) -> dict[str, Any]:
    return {
        "address": address, "state": "live", "labels": {}, "status_ms": 1797415200000,
        "status": {"app": "claude-code", "state": "blocked"},
        "foreground": {"argv": ["claude"], "name": "2.1.348", "pid": pid, "cwd": "/w"}, **changes,
    }


class FakeHc:
    def __init__(self) -> None:
        self.terminals = {"t1": terminal()}
        self.labelled: list[list[str]] = []

    def __call__(self, argv: list[str], **_: Any) -> CommandResult:
        if argv[1:3] == ["server", "status"]:
            return CommandResult(0, json.dumps({"core": {"id": CORE}}), "")
        if argv[1] == "ls":
            rows = [{"address": a} for a in (*self.terminals, "tower/t9")]
            return CommandResult(0, json.dumps({"terminals": rows}), "")
        if argv[1] == "get":
            return CommandResult(0, json.dumps(self.terminals[argv[2]]), "")
        if argv[1] == "label":
            self.labelled.append(argv[2:])
            return CommandResult(0, "{}", "")
        raise AssertionError(argv)


@pytest.fixture
def hc(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeHc:
    fake = FakeHc()
    monkeypatch.setattr(herdr, "_run", fake)
    sessions = tmp_path / "claude-config" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "4242.json").write_text(json.dumps({"pid": 4242, "sessionId": NATIVE}), encoding="utf-8")
    monkeypatch.setattr(claude, "process_start", lambda pid, run=None: "Wed Dec 16 09:00:00 2026")
    monkeypatch.setattr(claude, "running_state", lambda *a, **k: "running")
    record = {"schema_version": 0, "id": SID, "tool": "claude", "native_id": NATIVE, "state": "open",
              "cwd": str(tmp_path), "started_at": NOW, "updated_at": NOW}
    (state_root / "sessions").mkdir(parents=True)
    (state_root / "sessions" / f"{SID}.json").write_text(json.dumps(record), encoding="utf-8")
    return fake


def output(capsys: pytest.CaptureFixture[str], *argv: str) -> Any:
    assert cli.main(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


def test_terminal_facts_come_from_this_cores_live_terminals(hc: FakeHc) -> None:
    hc.terminals["t2"] = terminal("t2", state="finished")

    [found] = herdr.terminals()

    assert (found.terminal, found.tool, found.pid, found.status) == ("t1", "claude", 4242, "blocked")


@pytest.mark.parametrize(("argv", "tool"), [
    (["node", "/usr/bin/codex", "--no-daemon"], "codex"), (["/opt/bin/.opencode"], "opencode"),
    (["agy"], "agy"), (["/bin/zsh", "-l"], ""), ([], ""),
])
def test_the_foreground_command_names_the_agent(hc: FakeHc, argv: list[str], tool: str) -> None:
    hc.terminals["t1"] = terminal(foreground={"argv": argv, "pid": 1})

    assert herdr.terminals()[0].tool == tool


def test_list_joins_merges_live_status_and_labels_the_terminal(
    hc: FakeHc, capsys: pytest.CaptureFixture[str]
) -> None:
    [entry] = output(capsys, "list", "--json")["entries"]

    assert (entry["terminal"], entry["status"]) == ("t1", "waiting")
    assert hc.labelled == [["t1", f"fovea_session={SID}", "fovea_pid=4242"]]


def test_snapshot_carries_joins_and_changes_no_terminal(hc: FakeHc, capsys: pytest.CaptureFixture[str]) -> None:
    snap = output(capsys, "snapshot", "--host-json")

    assert snap["herdr_core_id"] == CORE
    assert snap["joins"] == [{"session_id": SID, "terminal": "t1", "via": "process", "status": "waiting",
                              "status_at": "2026-12-16T10:00:00Z"}]
    assert hc.labelled == []


def test_a_stale_snapshot_supplies_no_terminal_or_live_status(hc: FakeHc, capsys: pytest.CaptureFixture[str]) -> None:
    snap = output(capsys, "snapshot", "--host-json")

    [current] = triage.build([snap], now=snap["read_at"])
    [stale] = triage.build([snap], now="2099-01-01T00:00:00Z")

    assert (current.terminal, current.status) == ("t1", "waiting")
    assert (stale.terminal, stale.status, stale.stale) == ("", "unknown", True)


def test_a_failed_hc_leaves_sessions_unjoined(
    hc: FakeHc, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(argv: list[str], **_: Any) -> CommandResult:
        if argv[1] == "server":
            return hc(argv)
        return CommandResult(1, "", "boom")

    monkeypatch.setattr(herdr, "_run", broken)

    assert output(capsys, "snapshot", "--host-json")["joins"] == []


@pytest.mark.parametrize(("core", "address", "gone"), [
    (CORE, "t7", "t7"), (CORE, "t1", None), ("another-core", "t7", None),
])
def test_a_recorded_terminal_of_this_core_that_is_no_longer_live_is_reported_gone(
    hc: FakeHc, state_root: Path, capsys: pytest.CaptureFixture[str], core: str, address: str, gone: str | None
) -> None:
    hc.terminals["t1"] = terminal(foreground={"argv": ["/bin/zsh"], "pid": 1})
    path = state_root / "sessions" / f"{SID}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**record, "herdr": {"core_id": core, "terminal": address}}), encoding="utf-8")

    joins = output(capsys, "snapshot", "--host-json")["joins"]

    assert next((j.get("gone") for j in joins), None) == gone


def claude_file(tmp_path: Path, pid: int) -> None:
    path = tmp_path / "claude-config" / "sessions" / f"{pid}.json"
    path.write_text(json.dumps({"pid": pid, "sessionId": NATIVE}), encoding="utf-8")


@pytest.mark.parametrize("leftover", [1111, 9999])
def test_a_dead_process_file_does_not_hide_the_live_one(
    hc: FakeHc, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], leftover: int
) -> None:
    claude_file(tmp_path, leftover)
    monkeypatch.setattr(claude, "pid_alive", lambda pid: pid == 4242)

    [join] = output(capsys, "snapshot", "--host-json")["joins"]

    assert join["terminal"] == "t1"


def test_one_session_live_in_two_terminals_is_ambiguous(
    hc: FakeHc, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    claude_file(tmp_path, 5555)
    hc.terminals["t2"] = terminal("t2", pid=5555)
    monkeypatch.setattr(claude, "pid_alive", lambda pid: True)

    [join] = output(capsys, "snapshot", "--host-json")["joins"]

    assert "terminal" not in join and join["ambiguous"]


def record_terminal(state_root: Path, address: str, **changes: str) -> None:
    path = state_root / "sessions" / f"{SID}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    herdr_at = {"core_id": CORE, "terminal": address}
    path.write_text(json.dumps({**record, **changes, "herdr": herdr_at}), encoding="utf-8")


def gone_terminals(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [j["gone"] for j in output(capsys, "snapshot", "--host-json")["joins"] if "gone" in j]


def test_a_background_session_never_reports_its_recorded_terminal_gone(
    hc: FakeHc, state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "claude-config" / "sessions" / "4242.json").write_text(
        json.dumps({"pid": 4242, "sessionId": NATIVE, "kind": "bg"}), encoding="utf-8"
    )
    hc.terminals.clear()
    record_terminal(state_root, "t7")

    assert gone_terminals(capsys) == []


@pytest.mark.parametrize(("shared", "gone"), [(True, []), (False, ["t7"])])
def test_a_shared_daemon_session_never_reports_its_recorded_terminal_gone(
    hc: FakeHc, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    shared: bool, gone: list[str],
) -> None:
    monkeypatch.setattr(AgentLocks, "codex", lambda self: {NATIVE: Liveness("running", 4242, shared)})
    hc.terminals.clear()
    record_terminal(state_root, "t7", tool="codex")

    assert gone_terminals(capsys) == gone


def test_a_terminal_whose_details_cannot_be_read_is_not_reported_gone(
    hc: FakeHc, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unreadable(argv: list[str], **_: Any) -> CommandResult:
        return CommandResult(1, "", "boom") if argv[1] == "get" else hc(argv)

    monkeypatch.setattr(herdr, "_run", unreadable)
    record_terminal(state_root, "t1")

    assert gone_terminals(capsys) == []


def test_a_gone_terminal_alone_does_not_pull_usage(
    hc: FakeHc, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pulled: list[set[str]] = []
    monkeypatch.setattr(usage_readings, "pulled_for", lambda sessions, ids: pulled.append(set(ids)) or {})
    monkeypatch.setattr(claude, "process_files", lambda *a, **k: [])
    hc.terminals.clear()
    record_terminal(state_root, "t7")

    assert gone_terminals(capsys) == ["t7"]
    assert pulled == [set()]
