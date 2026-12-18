"""`fovea show` probes only what it was asked about, and shows the same thing as a full read."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters.agent import claude
from fovea.commands import targets
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import session as session_lc
from test_list_show_snapshot import (
    ENV,
    add_worktree,
    launch,
    run_cli,
    running,
    standalone,
    two_agents,
)
from test_terminals import CORE, SID, FakeHc, hc, output, terminal

__all__ = ["hc", "running", "two_agents"]


@pytest.fixture
def probed(two_agents: dict[str, Any], repo: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Session IDs checked, on a host that also has a helper in workstream A and a standalone session."""
    two_agents["helper"] = launch(two_agents["wt_a"], "opencode", "ses_help", two_agents["ws_a"]["id"], role="helper")
    two_agents["alone"] = standalone("claude", "c-alone", repo, "governor")
    seen: list[str] = []

    def check_factory(caller: str = "", *_: Any) -> Any:
        def check(rec: dict[str, Any]) -> str:
            seen.append(str(rec.get("id")))
            return "running"

        return check

    monkeypatch.setattr("fovea.commands.runtime.running_check", check_factory)
    return seen


@pytest.fixture
def settings_read(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Workstreams whose settings were resolved."""
    read: list[str] = []
    real = targets.workstream_settings

    def recording(entry: Any, resolver: Any) -> Any:
        read.append(entry.id)
        return real(entry, resolver)

    monkeypatch.setattr(targets, "workstream_settings", recording)
    return read


def test_a_workstream_id_probes_only_its_sessions(
    probed: list[str], two_agents: dict[str, Any], settings_read: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = run_cli(capsys, "show", two_agents["ws_a"]["id"], "--json")

    mine = {two_agents["sid_a"], two_agents["helper"]}
    assert rc == 0 and {s["id"] for s in json.loads(out)["sessions"]} == mine
    assert sorted(probed) == sorted(mine) and set(settings_read) == {two_agents["ws_a"]["id"]}


def test_a_linked_session_still_shows_its_siblings(
    probed: list[str], two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = run_cli(capsys, "show", two_agents["helper"], "--json")

    mine = {two_agents["sid_a"], two_agents["helper"]}
    assert rc == 0 and {s["id"] for s in json.loads(out)["workstream"]["sessions"]} == mine
    assert sorted(probed) == sorted(mine)


def test_a_standalone_session_probes_itself(
    probed: list[str], two_agents: dict[str, Any], settings_read: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = run_cli(capsys, "show", two_agents["alone"], "--json")

    assert rc == 0 and json.loads(out)["id"] == two_agents["alone"]
    assert probed == [two_agents["alone"]] and settings_read == []


def test_the_current_worktree_probes_only_its_sessions(
    probed: list[str], two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = run_cli(capsys, "show", "--dir", str(two_agents["wt_b"]), "--json")

    assert rc == 0 and json.loads(out)["id"] == two_agents["ws_b"]["id"]
    assert probed == [two_agents["sid_b"]]


def test_an_unrecorded_current_worktree_probes_only_sessions_in_it(
    probed: list[str], two_agents: dict[str, Any], repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    loose = add_worktree(repo, tmp_path, "loose")
    inside = str(session_lc.start(AgentSessionFacts(tool="claude", native_id="c-in", cwd=str(loose)), env=ENV).record["id"])

    rc, out = run_cli(capsys, "show", "--dir", str(loose), "--json")
    found = json.loads(out)

    assert rc == 0 and found["kind"] == "worktree" and [s["id"] for s in found["sessions"]] == [inside]
    assert probed == [inside]


@pytest.mark.parametrize(("ident", "code", "text"), [
    ("Is7", 0, "add widget"),
    ("loose", 0, "loose"),
    ("ws-000000000000", 1, "no workstream or session found for ws-000000000000"),
    ("claude-missing", 1, "no workstream or session found for claude-missing"),
])
def test_anything_else_still_searches_the_whole_host(
    probed: list[str], two_agents: dict[str, Any], repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ident: str, code: int, text: str,
) -> None:
    add_worktree(repo, tmp_path, "loose")

    rc, out = run_cli(capsys, "show", ident)

    assert rc == code and text in out
    assert len(probed) == 4


def rival(state_root: Path, native: str, captured_at: str) -> None:
    """Another Claude session that last reported from `t1`."""
    path = state_root / "sessions" / f"{SID}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    claim = {"terminal": "t1", "core_id": CORE}
    path.write_text(json.dumps({**record, "herdr": {**claim, "captured_at": "2026-12-16T10:00:00Z"}}), encoding="utf-8")
    other = {**record, "id": f"claude-{native}", "native_id": native, "herdr": {**claim, "captured_at": captured_at}}
    (state_root / "sessions" / f"claude-{native}.json").write_text(json.dumps(other), encoding="utf-8")


@pytest.mark.parametrize(("rival_state", "joined"), [("running", False), ("not_running", True)])
def test_a_rival_for_the_same_terminal_is_checked(
    hc: FakeHc, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    rival_state: str, joined: bool,
) -> None:
    rival(state_root, "later", "2026-12-16T10:05:00Z")
    monkeypatch.setattr(claude, "running_state", lambda native, *a, **k: rival_state if native == "later" else "running")

    shown = output(capsys, "show", SID, "--json")
    listed = {e["session_id"]: e for e in output(capsys, "list", "--json")["entries"]}[SID]

    assert (shown["status"] == "waiting", listed["terminal"] == "t1") == (joined, joined)


def test_a_session_in_another_terminal_is_not_checked(
    hc: FakeHc, state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = json.loads((state_root / "sessions" / f"{SID}.json").read_text(encoding="utf-8"))
    other = {**record, "id": "claude-other", "native_id": "other"}
    (state_root / "sessions" / "claude-other.json").write_text(json.dumps(other), encoding="utf-8")
    (tmp_path / "claude-config" / "sessions" / "5555.json").write_text(
        json.dumps({"pid": 5555, "sessionId": "other"}), encoding="utf-8"
    )
    hc.terminals["t2"] = terminal("t2", pid=5555)
    monkeypatch.setattr(claude, "pid_alive", lambda pid: True)
    checked: list[str] = []
    monkeypatch.setattr(claude, "running_state", lambda native, *a, **k: checked.append(native) or "running")

    assert output(capsys, "show", SID, "--json")["status"] == "waiting"
    assert set(checked) == {record["native_id"]}
