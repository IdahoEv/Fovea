"""`fovea takeover --here`: finding the calling session of a hand-started lead by worktree (ADR-0004)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.adapters.agent import claude, opencode
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import reviews
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from test_agy_adapter import add_row, held, lock_file, make_db
from test_codex import make_home, writer

ENV = LifecycleEnv()


@pytest.fixture
def ws(state_root: Path, worktree: Path) -> dict[str, Any]:
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=ENV,
    )


@pytest.fixture(autouse=True)
def no_claude_background(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude, "background_session_ids", lambda run=None: set())


@pytest.fixture
def opencode_sessions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The IDs OpenCode lists for any directory."""
    ids: list[str] = []
    monkeypatch.setattr(opencode, "listed_native_ids", lambda cwd, *_, **__: list(ids))
    monkeypatch.setattr(opencode, "worktree_native_ids", lambda worktree, *_, **__: list(ids))
    monkeypatch.setattr(opencode, "project_native_ids", lambda cwd, *_, **__: frozenset(ids))
    return ids


def record(tool: str, native: str, cwd: Path, ws_id: str = "", role: str = "lead") -> str:
    declaration = {"workstream_id": ws_id, "role": role, "purpose_source": "launcher"} if ws_id else None
    facts = AgentSessionFacts(tool=tool, native_id=native, cwd=str(cwd))
    return str(session_lc.start(facts, env=ENV, declaration=declaration).record["id"])


def claude_process(native: str, cwd: Path, **extra: Any) -> None:
    directory = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
    directory.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    data = {"pid": pid, "sessionId": native, "cwd": str(cwd), "procStart": claude.process_start(pid), **extra}
    (directory / f"{native}.json").write_text(json.dumps(data), encoding="utf-8")


def takeover(worktree: Path, *args: str) -> int:
    return cli.main(["takeover", "--here", "--yes", "--dir", str(worktree), *args])


def snapshot_records() -> dict[str, str]:
    return {str(r["id"]): json.dumps(r, sort_keys=True) for r in query.list_sessions()}


def assert_replaced(old_id: str, new_id: str, ws_id: str) -> None:
    old, new = query.read_session(old_id), query.read_session(new_id)
    assert old is not None and new is not None
    assert (old["state"], old["end_reason"], old["role"]) == ("ended", "replaced", "helper")
    assert (new["state"], new["role"], new["workstream_id"]) == ("open", "lead", ws_id)


def test_claude_live_process_without_a_record_is_linked(ws: dict[str, Any], worktree: Path) -> None:
    old = record("claude", "old", worktree, ws["id"])
    claude_process("new", worktree)
    claude_process("warm", worktree, spare=True)
    record("claude", "warm", worktree)
    assert takeover(worktree, "--tool", "claude") == 0
    assert_replaced(old, "claude-new", ws["id"])


def test_opencode_open_record_wins_over_listed_history(
    ws: dict[str, Any], worktree: Path, opencode_sessions: list[str]
) -> None:
    old = record("claude", "old", worktree, ws["id"])
    new = record("opencode", "ses_new", worktree)
    opencode_sessions.extend(["ses_new", "ses_past"])
    assert takeover(worktree, "--tool", "opencode") == 0
    assert_replaced(old, new, ws["id"])


def test_opencode_listed_session_without_a_record_is_linked(
    ws: dict[str, Any], worktree: Path, opencode_sessions: list[str]
) -> None:
    old = record("claude", "old", worktree, ws["id"])
    opencode_sessions.append("ses_new")
    assert takeover(worktree, "--tool", "opencode") == 0
    assert_replaced(old, "opencode-ses_new", ws["id"])


@pytest.mark.parametrize("tool", ["claude", "opencode"])
def test_several_candidates_are_listed_and_nothing_changes(
    tool: str, ws: dict[str, Any], worktree: Path, opencode_sessions: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    for native in ("one", "two"):
        record(tool, native, worktree)
        opencode_sessions.append(native)
        if tool == "claude":
            claude_process(native, worktree)
    before = snapshot_records()
    assert takeover(worktree, "--tool", tool) == 1
    err = capsys.readouterr().err
    assert f"{tool}-one" in err and f"{tool}-two" in err and "calling" in err
    assert snapshot_records() == before


def test_no_candidate_fails_naming_the_calling_session(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record("claude", "dead", worktree)
    assert takeover(worktree, "--tool", "claude") == 1
    assert "--session" in (err := capsys.readouterr().err) and "calling" in err


def test_codex_thread_without_a_record_is_linked(
    ws: dict[str, Any], worktree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = record("claude", "old", worktree, ws["id"])
    home = make_home(tmp_path, [("t-new", str(worktree), 20, 0), ("t-past", str(worktree), 10, 0)])
    monkeypatch.setenv("CODEX_HOME", str(home))
    with writer(home, "t-new"):
        assert takeover(worktree, "--tool", "codex") == 0
    assert_replaced(old, "codex-t-new", ws["id"])
    assert query.read_session("codex-t-past") is None


@pytest.fixture
def agy_root(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    root = tmp_path / "home" / ".gemini" / "antigravity-cli"
    (root / "presence").mkdir(parents=True)
    make_db(root)
    yield root


def test_agy_stale_open_record_is_not_a_candidate(ws: dict[str, Any], worktree: Path, agy_root: Path) -> None:
    old = record("claude", "old", worktree, ws["id"])
    uris = json.dumps([worktree.resolve().as_uri()])
    for conv in ("stale", "live"):
        add_row(agy_root, conv, workspace_uris=uris)
        record("agy", conv, worktree)
    lock_file(agy_root, "stale")
    with held(lock_file(agy_root, "live")):
        assert takeover(worktree, "--tool", "agy") == 0
    assert_replaced(old, "agy-live", ws["id"])


@pytest.mark.parametrize(
    "command",
    [
        ["takeover", "--here", "--yes"],
        ["takeover", "--launcher", "none", "--yes"],
        ["prompt", "kickoff"],
        ["phase", "WIP"],
        ["phase", "--ok", "--workstream", "WS"],
    ],
)
def test_session_and_tool_disagreeing_changes_nothing(
    command: list[str], ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = record("claude", "old", worktree, ws["id"])
    before = snapshot_records()
    stage = query.read_workstream(worktree)
    argv = [*(ws["id"] if a == "WS" else a for a in command), "--session", old, "--tool", "codex", "--dir", str(worktree)]
    assert cli.main(argv) == 1
    err = capsys.readouterr().err
    assert old in err and "codex" in err
    assert snapshot_records() == before
    after = query.read_workstream(worktree)
    assert stage is not None and after is not None and after.record == stage.record


def test_current_lead_is_told_it_is_already_lead(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lead_id = record("claude", "me", worktree, ws["id"])
    claude_process("me", worktree)
    kickoff = paths.worktree_state_dir(worktree) / "fovea-kickoff.md"
    kickoff.parent.mkdir(parents=True, exist_ok=True)
    kickoff.write_text("Step 1: kickoff", encoding="utf-8")
    before = snapshot_records()
    for args in (("--session", lead_id, "--kickoff"), ("--tool", "claude")):
        assert takeover(worktree, *args) == 0
        out = capsys.readouterr().out
        assert "already lead" in out and "replaced" not in out
    assert snapshot_records() == before


def _reviewed(worktree: Path) -> None:
    reviews.set_stage(worktree, "review", env=ENV)
    reviews.transition(worktree, "local", "start", env=ENV)
    pr_lc.record_pr(worktree, number=5, state="open", env=ENV)


def _merged(worktree: Path) -> None:
    pr_lc.record_pr(worktree, number=5, state="merged", env=ENV)


@pytest.mark.parametrize(("state", "tags"), [(_reviewed, ("L1", "PR")), (_merged, ("DONE",))])
def test_list_shows_one_workstream_row_for_the_new_lead(
    state: Any, tags: tuple[str, ...], ws: dict[str, Any], worktree: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    record("claude", "old", worktree, ws["id"])
    state(worktree)
    home = make_home(tmp_path, [("t-new", str(worktree), 20, 0)])
    monkeypatch.setenv("CODEX_HOME", str(home))
    with writer(home, "t-new"):
        assert takeover(worktree, "--tool", "codex") == 0
        capsys.readouterr()
        assert cli.main(["list", "--json"]) == 0
        entries = json.loads(capsys.readouterr().out)["entries"]
    [row] = entries
    assert (row["glyph"], row["agent"], row["workstream_id"]) == ("≋", "codex", ws["id"])
    assert all(any(tag in shown for shown in row["tags"]) for tag in tags), row["tags"]


def test_opencode_older_open_record_does_not_beat_a_newer_listed_session(
    ws: dict[str, Any], worktree: Path, opencode_sessions: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    record("opencode", "ses_old", worktree, ws["id"])
    opencode_sessions.extend(["ses_new", "ses_old"])
    before = snapshot_records()
    assert takeover(worktree, "--tool", "opencode") == 1
    err = capsys.readouterr().err
    assert "opencode-ses_new" in err and "opencode-ses_old" in err
    assert snapshot_records() == before


@pytest.mark.parametrize("recorded", [False, True])
def test_codex_thread_without_a_lock_is_not_a_candidate(
    recorded: bool, ws: dict[str, Any], worktree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record("claude", "old", worktree, ws["id"])
    home = make_home(tmp_path, [("t-past", str(worktree), 10, 0)])
    monkeypatch.setenv("CODEX_HOME", str(home))
    if recorded:
        record("codex", "t-past", worktree)
    before = snapshot_records()
    assert takeover(worktree, "--tool", "codex") == 1
    assert snapshot_records() == before


@pytest.mark.parametrize("tool", ["claude", "codex"])
def test_session_started_in_a_subdirectory_is_found(
    tool: str, ws: dict[str, Any], worktree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = record("claude", "old", worktree, ws["id"])
    sub = worktree / "src"
    sub.mkdir()
    home = make_home(tmp_path, [("t-new", str(sub), 20, 0)])
    monkeypatch.setenv("CODEX_HOME", str(home))
    if tool == "claude":
        claude_process("t-new", sub)
    with writer(home, "t-new"):
        assert takeover(worktree, "--tool", tool) == 0
    assert_replaced(old, f"{tool}-t-new", ws["id"])


def test_claude_process_in_a_nested_worktree_is_not_a_candidate(ws: dict[str, Any], worktree: Path) -> None:
    record("claude", "old", worktree, ws["id"])
    nested = worktree / ".claude" / "worktrees" / "other"
    nested.mkdir(parents=True)
    (nested / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    claude_process("elsewhere", nested)
    before = snapshot_records()
    assert takeover(worktree, "--tool", "claude") == 1
    assert snapshot_records() == before


def test_refused_takeover_records_nothing(ws: dict[str, Any], worktree: Path) -> None:
    record("claude", "old", worktree, ws["id"])
    claude_process("old", worktree)
    claude_process("new", worktree)
    before = snapshot_records()
    argv = ["takeover", "--here", "--dir", str(worktree), "--tool", "opencode"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(opencode, "worktree_native_ids", lambda *_, **__: ["ses_new"])
        assert cli.main(argv) == 3
    assert snapshot_records() == before


@pytest.mark.parametrize("session", ["claude", "claude-"])
def test_session_without_a_native_id_is_refused(
    session: str, ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record("claude", "old", worktree, ws["id"])
    claude_process("new", worktree)
    before = snapshot_records()
    assert takeover(worktree, "--session", session) == 1
    assert "<tool>-<native_id>" in capsys.readouterr().err
    assert snapshot_records() == before


def test_opencode_current_lead_is_told_it_is_already_lead(
    ws: dict[str, Any], worktree: Path, opencode_sessions: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    record("opencode", "ses_me", worktree, ws["id"])
    opencode_sessions.append("ses_me")
    before = snapshot_records()
    assert takeover(worktree, "--tool", "opencode") == 0
    assert "already lead" in capsys.readouterr().out
    assert snapshot_records() == before


@pytest.mark.parametrize("tool", ["claude", "opencode"])
def test_list_shows_the_new_claude_or_opencode_lead_on_the_workstream_row(
    tool: str, ws: dict[str, Any], worktree: Path, opencode_sessions: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    record("claude", "old", worktree, ws["id"])
    _reviewed(worktree)
    if tool == "claude":
        claude_process("new", worktree)
    else:
        opencode_sessions.append("new")
    assert takeover(worktree, "--tool", tool) == 0
    capsys.readouterr()
    assert cli.main(["list", "--json"]) == 0
    [row] = json.loads(capsys.readouterr().out)["entries"]
    shown_as = f"{tool}?" if tool == "opencode" else tool
    assert (row["glyph"], row["agent"], row["workstream_id"]) == ("≋", shown_as, ws["id"])
    assert all(any(tag in shown for shown in row["tags"]) for tag in ("L1", "PR")), row["tags"]
