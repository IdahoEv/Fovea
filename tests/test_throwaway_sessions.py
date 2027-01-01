"""#258: Fovea-launched and linked sessions are always recorded; headless and scratch-folder runs never."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from conftest import make_repo
from fovea import hook
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import throwaway
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query


def tmpdir() -> Path:
    return Path(os.environ["TMPDIR"])


def run_hook(
    event: str,
    payload: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    *,
    os_env: dict[str, str] | None = None,
    tool: str = "claude",
) -> tuple[int, str]:
    argv = ["--tool", tool, event] if tool != "claude" else [event]
    rc = hook.main(argv, stdin=io.StringIO(json.dumps(payload)), os_env={**os.environ, **(os_env or {})})
    captured = capsys.readouterr()
    return rc, captured.out + captured.err


def claude_start(native_id: str, cwd: str) -> dict[str, Any]:
    return {"session_id": native_id, "cwd": cwd, "source": "startup"}


def test_temp_cwd_matches_the_temp_root_and_job_dirs(tmp_path: Path) -> None:
    env: dict[str, str] = {"HOME": str(tmp_path), "TMPDIR": str(tmpdir())}
    # With no TMPDIR, `tempfile`'s root is `/tmp`.
    assert throwaway.is_temp_cwd("/tmp/scratch", os_env={"HOME": str(tmp_path)})
    assert throwaway.is_temp_cwd(str(tmpdir() / "run" / "sub"), os_env=env)
    assert throwaway.is_temp_cwd(str(tmp_path / ".claude" / "jobs" / "j1" / "tmp"), os_env=env)
    assert throwaway.is_temp_cwd(str(tmp_path / ".claude" / "jobs" / "j1" / "tmp" / "Fovea-125"), os_env=env)
    assert throwaway.is_temp_cwd(
        str(tmp_path / "cc" / "jobs" / "j9" / "tmp"), os_env={**env, "CLAUDE_CONFIG_DIR": str(tmp_path / "cc")}
    )
    assert not throwaway.is_temp_cwd(str(tmp_path / "repo"), os_env=env)
    assert not throwaway.is_temp_cwd(str(tmp_path / ".claude" / "jobs" / "j1"), os_env=env)
    assert not throwaway.is_temp_cwd(str(tmp_path / ".claude" / "sessions"), os_env=env)
    assert not throwaway.is_temp_cwd("", os_env=env)


def test_a_symlinked_temp_alias_is_still_temp(tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(tmpdir(), target_is_directory=True)
    assert throwaway.is_temp_cwd(str(alias / "run"), os_env={"TMPDIR": str(tmpdir()), "HOME": str(tmp_path)})


def test_a_claude_session_in_a_temp_folder_creates_no_record(worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run_hook("SessionStart", claude_start("c1", str(tmpdir() / "scratch")), capsys)
    assert rc == 0 and "session_id: claude-c1" in out and "role: unlinked" in out
    assert query.read_session("claude-c1") is None

    for event, payload in (
        ("UserPromptSubmit", {"session_id": "c1", "cwd": str(tmpdir() / "scratch"), "prompt": "go"}),
        ("Notification", {"session_id": "c1", "cwd": str(tmpdir() / "scratch"), "message": "permission"}),
        ("Stop", {"session_id": "c1", "cwd": str(tmpdir() / "scratch")}),
    ):
        rc, out = run_hook(event, payload, capsys)
        assert rc == 0 and out == ""
    assert query.read_session("claude-c1") is None


def test_claude_print_mode_creates_no_record_but_background_jobs_do(
    worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, _ = run_hook("SessionStart", claude_start("p1", str(worktree)), capsys, os_env={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
    assert rc == 0 and query.read_session("claude-p1") is None

    rc, _ = run_hook("SessionStart", claude_start("b1", str(worktree)), capsys, os_env={"CLAUDE_CODE_ENTRYPOINT": "cli"})
    assert rc == 0 and query.read_session("claude-b1") is not None

    # `--bg` jobs also report an unattended session, but through the `cli` entrypoint; they stay recorded.
    rc, _ = run_hook(
        "SessionStart", claude_start("b2", str(worktree)), capsys,
        os_env={"CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SESSION_ATTENDED": "0"},
    )
    assert rc == 0 and query.read_session("claude-b2") is not None


def test_agy_print_mode_creates_no_record(worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = {"conversationId": "a1", "cwd": str(worktree)}
    rc, _ = run_hook("SessionStart", {**base, "lastUserInput": "do it"}, capsys, tool="agy")
    assert rc == 0 and query.read_session("agy-a1") is None

    rc, _ = run_hook("SessionStart", base, capsys, tool="agy")
    assert rc == 0 and query.read_session("agy-a1") is not None


def test_a_later_agy_event_without_the_prompt_still_creates_no_record(
    worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Print mode shows only in the SessionStart payload; later events carry no lastUserInput.
    rc, _ = run_hook(
        "SessionStart", {"conversationId": "p2", "cwd": str(worktree), "lastUserInput": "go"}, capsys, tool="agy"
    )
    assert rc == 0 and query.read_session("agy-p2") is None
    for event, extra in (("PreInvocation", {"invocationNum": 0}), ("Stop", {})):
        rc, _ = run_hook(event, {"conversationId": "p2", "cwd": str(worktree), **extra}, capsys, tool="agy")
        assert rc == 0 and query.read_session("agy-p2") is None


def test_a_later_agy_event_of_a_launched_conversation_still_records(
    worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workstream_id = "ws-" + "ab12cd34ef56"
    session_lc.prepare_launch(worktree, tool="agy", workstream_id=workstream_id, role="lead", env=LifecycleEnv())
    rc, _ = run_hook(
        "PreInvocation", {"conversationId": "l2", "cwd": str(worktree), "invocationNum": 0}, capsys, tool="agy"
    )
    assert rc == 0
    rec = query.read_session("agy-l2")
    assert rec is not None and rec["workstream_id"] == workstream_id


def test_codex_exec_cannot_be_told_apart_so_it_records(worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Verified on codex-cli 0.172.0: `codex exec` sends the same payload and env as an interactive
    # start, so its record appears and is removed by the sweep once the run exits.
    rc, _ = run_hook("SessionStart", claude_start("x1", str(worktree)), capsys, tool="codex")
    assert rc == 0 and query.read_session("codex-x1") is not None


def test_a_pending_launch_records_even_in_a_temp_folder() -> None:
    repo = make_repo(tmpdir() / "launched")
    env = LifecycleEnv()
    workstream_id = "ws-" + "ab12cd34ef56"
    session_lc.prepare_launch(repo, tool="claude", workstream_id=workstream_id, role="lead", env=env)

    facts = AgentSessionFacts(tool="claude", native_id="l1", cwd=str(repo))
    result = session_lc.start_from_pending(facts, env=env)
    rec = query.read_session("claude-l1")
    assert rec is not None and rec["workstream_id"] == workstream_id and result.created

    # An `opencode-headless` launch records the same way: the declaration, not the display target.
    session_lc.prepare_launch(repo, tool="opencode", workstream_id=workstream_id, role="helper", env=env)
    result = session_lc.start_from_pending(
        AgentSessionFacts(tool="opencode", native_id="o1", cwd=str(repo)), env=env
    )
    rec = query.read_session("opencode-o1")
    assert rec is not None and rec["workstream_id"] == workstream_id and result.created


def test_a_subagent_declaration_records_even_headless() -> None:
    facts = AgentSessionFacts(tool="claude", native_id="sub1", cwd=str(tmpdir() / "scratch"), headless=True)
    session_lc.start(facts, env=LifecycleEnv(), declaration={"parent_id": "claude-main"})
    assert query.read_session("claude-sub1") is not None


def test_an_existing_record_in_a_temp_folder_is_refreshed_not_dropped(capsys: pytest.CaptureFixture[str]) -> None:
    env = LifecycleEnv()
    session_lc.start(AgentSessionFacts(tool="claude", native_id="e1", cwd="/nowhere"), env=env)
    rc, _ = run_hook("SessionStart", claude_start("e1", str(tmpdir() / "scratch")), capsys)
    rec = query.read_session("claude-e1")
    assert rc == 0 and rec is not None and rec["cwd"] == str(tmpdir() / "scratch")


def test_a_headless_fork_of_a_recorded_session_creates_no_record(
    worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = LifecycleEnv()
    session_lc.start(AgentSessionFacts(tool="claude", native_id="orig", cwd=str(worktree)), env=env)

    fork = {"session_id": "forked", "cwd": str(worktree), "source": "fork", "previous_session_id": "orig"}
    rc, out = run_hook("SessionStart", fork, capsys, os_env={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
    assert rc == 0 and "session_id: claude-forked" in out
    assert query.read_session("claude-forked") is None
    assert query.read_session("claude-orig") is not None  # the original keeps its record

    rc, _ = run_hook("SessionStart", fork, capsys, os_env={"CLAUDE_CODE_ENTRYPOINT": "cli"})
    assert rc == 0 and query.read_session("claude-forked") is not None  # an interactive fork records


def test_a_headless_clear_ends_the_predecessor_but_creates_no_record(
    worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = LifecycleEnv()
    session_lc.start(AgentSessionFacts(tool="claude", native_id="before", cwd=str(worktree)), env=env)

    cleared = {"session_id": "after", "cwd": str(worktree), "source": "clear", "previous_session_id": "before"}
    rc, out = run_hook("SessionStart", cleared, capsys, os_env={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
    assert rc == 0 and "session_id: claude-after" in out
    assert query.read_session("claude-after") is None
    # Unlinked and quiet, the predecessor is cleaned up as in an interactive `/clear`.
    assert query.read_session("claude-before") is None


def test_a_headless_clear_keeps_a_linked_predecessor_for_its_workstream(
    worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = LifecycleEnv()
    workstream_id = "ws-" + "ab12cd34ef56"
    session_lc.prepare_launch(worktree, tool="claude", workstream_id=workstream_id, role="lead", env=env)
    session_lc.start_from_pending(AgentSessionFacts(tool="claude", native_id="lead1", cwd=str(worktree)), env=env)

    cleared = {"session_id": "after", "cwd": str(worktree), "source": "clear", "previous_session_id": "lead1"}
    rc, _ = run_hook("SessionStart", cleared, capsys, os_env={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
    assert rc == 0 and query.read_session("claude-after") is None
    # A linked record is never destroyed by a clear: it stays ended for its workstream, as interactively.
    before = query.read_session("claude-lead1")
    assert before is not None and before["state"] == "ended" and before["end_reason"] == "clear"
    assert before["workstream_id"] == workstream_id


def test_resuming_without_a_record_prints_context_instead_of_failing(
    worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    headless = run_hook(
        "SessionStart",
        {"session_id": "r1", "cwd": str(worktree), "source": "resume", "previous_session_id": "gone"},
        capsys, os_env={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"},
    )
    scratch = run_hook(
        "SessionStart", {"session_id": "r2", "cwd": str(tmpdir() / "run"), "source": "resume"}, capsys
    )
    for rc, out in (headless, scratch):
        assert rc == 0 and "session_id: claude-r" in out and "no session record" not in out


class CliProbe:
    """The E1 cascade's view of a calling session: its id and whether the run is one-shot."""

    def __init__(self, tool: str, *, headless: bool = False, env_id: str = "") -> None:
        self.tool, self._headless, self._env_id = tool, headless, env_id

    def env_native_id(self) -> str:
        return self._env_id

    def headless_run(self) -> bool:
        return self._headless

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return None

    def running_state(self, record: dict[str, Any], caller_native_id: str = "") -> str:
        return "unknown"


def test_the_cli_cascade_never_records_a_throwaway_caller(worktree: Path) -> None:
    headless = CliProbe("claude", headless=True)
    with pytest.raises(session_lc.CallingSessionError, match="throwaway"):
        session_lc.resolve_calling(
            cwd=str(worktree), probe=headless, env=LifecycleEnv(), explicit_id="claude-p9"
        )
    assert query.read_session("claude-p9") is None

    scratch = CliProbe("opencode", env_id="ses_t1")
    with pytest.raises(session_lc.CallingSessionError, match="throwaway"):
        session_lc.resolve_calling(cwd=str(tmpdir() / "run"), probe=scratch, env=LifecycleEnv())
    assert query.read_session("opencode-ses_t1") is None


def test_a_declared_headless_caller_still_records(worktree: Path) -> None:
    env = LifecycleEnv()
    workstream_id = "ws-" + "ab12cd34ef56"
    session_lc.prepare_launch(worktree, tool="claude", workstream_id=workstream_id, role="lead", env=env)
    probe = CliProbe("claude", headless=True)
    res = session_lc.resolve_calling(cwd=str(worktree), probe=probe, env=env, explicit_id="claude-l9")
    assert res.record["workstream_id"] == workstream_id
    assert query.read_session("claude-l9") is not None
