"""A session destroyed at finish that calls `fovea` again gets a fresh unlinked record."""

from __future__ import annotations

from pathlib import Path

import pytest

from fovea import cli
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query

ENV = LifecycleEnv()
SID = "opencode-ses_back"


def returned(folder: Path) -> None:
    session_lc.start(AgentSessionFacts(tool="opencode", native_id="ses_back", cwd=str(folder)), env=ENV)


def listed(capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    assert cli.main(["list"]) == 0
    return capsys.readouterr().out


def test_it_is_hidden_once_its_directory_is_gone(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    returned(tmp_path / "gone-worktree")

    assert "ses_back" not in listed(capsys)
    record = query.read_session(SID)
    assert record is not None and "workstream_id" not in record


def test_it_shows_with_its_alert_and_dismiss_removes_it(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    returned(tmp_path / "gone-worktree")
    assert cli.main(["phase", "--attn", "--request", "Which DB?", "--session", SID, "--dir", str(tmp_path)]) == 0

    out = listed(capsys)
    assert "!" in out and "Which DB?" in out

    assert cli.main(["dismiss", SID, "--force"]) == 0
    assert query.read_session(SID) is None
