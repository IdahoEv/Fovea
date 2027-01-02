"""Codex and OpenCode push no stored reading, so their session names are read when views are built."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from fovea import cli
from fovea.commands import panel
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query

NAMES = {"codex-c1": "pane rows", "opencode-o1": "footer colors"}


def _db(path: Path, table: str, column: str, native_id: str, name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE {table} (id TEXT, {column} TEXT)")
    conn.execute(f"INSERT INTO {table} VALUES (?, ?)", (native_id, name))
    conn.commit()
    conn.close()


@pytest.fixture
def named_sessions(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda *a, **k: lambda _rec: "unknown")
    _db(tmp_path / "codex" / "state_5.sqlite", "threads", "name", "c1", "pane rows")
    _db(tmp_path / "data" / "opencode" / "opencode.db", "session_v2", "title", "o1", "footer colors")
    for tool, native_id in (("codex", "c1"), ("opencode", "o1")):
        session_lc.start(AgentSessionFacts(tool=tool, native_id=native_id, cwd=str(repo)), env=LifecycleEnv())


@pytest.mark.parametrize("argv", [["list", "--json", "--no-refresh"], ["snapshot", "--host-json"]])
def test_views_know_the_agents_own_session_names(
    argv: list[str], named_sessions: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(argv) == 0
    found = json.loads(capsys.readouterr().out)
    if "entries" in found:
        names = {row["session_id"]: row["name"] for row in found["entries"] if row["session_id"]}
    else:
        names = {sid: reading.get("session_name") for sid, reading in found["readings"].items()}
    assert names == NAMES


def test_an_opencode_placeholder_title_is_no_name(
    named_sessions: None, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    conn = sqlite3.connect(tmp_path / "data" / "opencode" / "opencode.db")
    conn.execute("UPDATE session_v2 SET title = 'New session - 2026-01-02T03:04:05.000Z'")
    conn.commit()
    conn.close()

    assert cli.main(["list", "--json", "--no-refresh"]) == 0

    entries = json.loads(capsys.readouterr().out)["entries"]
    assert {row["session_id"]: row["name"] for row in entries}["opencode-o1"] == repo.name


def test_a_name_alone_is_not_a_quota_reading(
    named_sessions: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["show", "codex-c1"]) == 0
    out = capsys.readouterr().out
    assert "pane rows" in out and "quota:" not in out


def test_the_footer_names_a_codex_session_by_its_thread(named_sessions: None, tmp_path: Path) -> None:
    user = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text("ui:\n  herdr:\n    codex-statusline: both\n", encoding="utf-8")

    lines = panel._footer_lines(query.load_host(), "codex-c1", local=True)

    assert "pane rows" in " ".join(str(span["text"]) for line in lines for span in line)
