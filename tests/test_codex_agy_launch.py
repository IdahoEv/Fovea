"""Tests for Codex and agy launchers, herdr display target, and Codex jump reasons."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters import exec as ex
from fovea.adapters.launcher import agy as agy_launcher
from fovea.adapters.launcher import codex as codex_launcher
from fovea.adapters.launcher import display as display_target
from fovea.adapters.ui import herdr
from fovea.commands import launch
from fovea.contracts import (
    DISPLAY_CORE,
    DISPLAY_HERDR,
    DISPLAY_NONE,
    DISPLAY_TERMINAL,
    AgentSessionFacts,
    DisplayResult,
    LaunchResult,
    LaunchSpec,
    TerminalFacts,
)
from fovea.install import agy as agy_install
from fovea.install import plan as install_plan
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths
from fovea.ui import join, jump


def test_target_for_codex_and_agy_prefers_herdr_then_terminal_then_none() -> None:
    for tool in ("codex", "agy"):
        assert display_target.target_for(tool, env={"HC_TERMINAL_ID": "t12"}, platform="darwin") == DISPLAY_HERDR
        assert display_target.target_for(tool, env={"HC_TERMINAL_ID": "t12"}, platform="linux") == DISPLAY_HERDR
        assert (
            display_target.target_for(tool, env={"TERM_PROGRAM": "Apple_Terminal"}, platform="darwin")
            == DISPLAY_TERMINAL
        )
        assert display_target.target_for(tool, env={"TERM_PROGRAM": "iTerm.app"}, platform="darwin") == DISPLAY_TERMINAL
        assert display_target.target_for(tool, env={}, platform="darwin") == DISPLAY_NONE
        assert display_target.target_for(tool, env={}, platform="linux") == DISPLAY_NONE
        assert display_target.target_for(f"{tool}-herdr", env={}, platform="linux") == DISPLAY_HERDR
        assert display_target.target_for(f"{tool}-terminal", env={}, platform="darwin") == DISPLAY_TERMINAL


def test_a_codex_caller_without_a_terminal_id_uses_a_running_herdr() -> None:
    daemon = {"CODEX_THREAD_ID": "abc"}
    for tool in ("codex", "agy"):
        assert display_target.target_for(tool, env=daemon, platform="linux", herdr_running=lambda: True, window_open=lambda: True) == DISPLAY_HERDR
        assert display_target.target_for(tool, env=daemon, platform="linux", herdr_running=lambda: False) == DISPLAY_NONE
        assert display_target.target_for(tool, env={}, platform="linux", herdr_running=lambda: True) == DISPLAY_CORE


@pytest.mark.parametrize("term_program", ["Apple_Terminal", "iTerm.app"])
def test_a_codex_caller_prefers_a_running_herdr_over_a_macos_terminal(term_program: str) -> None:
    daemon = {"CODEX_THREAD_ID": "abc", "TERM_PROGRAM": term_program}
    for tool in ("codex", "agy"):
        assert display_target.target_for(tool, env=daemon, platform="darwin", herdr_running=lambda: True, window_open=lambda: True) == DISPLAY_HERDR
        assert display_target.target_for(tool, env=daemon, platform="darwin", herdr_running=lambda: False) == DISPLAY_TERMINAL


def test_codex_and_agy_argv_and_message(tmp_path: Path) -> None:
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("Step 1: run fovea prompt kickoff", encoding="utf-8")
    codex_spec = LaunchSpec(tool="codex", worktree=str(tmp_path), kickoff_path=str(kickoff), display=DISPLAY_HERDR)
    agy_spec = LaunchSpec(tool="agy", worktree=str(tmp_path), kickoff_path=str(kickoff), display=DISPLAY_HERDR)

    seen: list[list[str]] = []

    def opener(_spec: LaunchSpec, args: list[str]) -> DisplayResult:
        seen.append(args)
        return DisplayResult(launched=True, message="opened herdr tab")

    codex_res = codex_launcher.launch(codex_spec, opener)
    agy_res = agy_launcher.launch(agy_spec, opener)
    assert codex_res.launched is True
    assert agy_res.launched is True
    assert seen[0][:2] == ["codex", "--no-daemon"]
    assert "Step 1: run fovea prompt kickoff" in seen[0][2]
    assert seen[1][:2] == ["agy", "--prompt-interactive"]
    assert "Step 1: run fovea prompt kickoff" in seen[1][2]


def test_herdr_tab_success_and_failure_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_bin = tmp_path / "codex"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setattr(display_target.shutil, "which", lambda _cmd, path=None: str(fake_bin))

    recorded_cmds: list[list[str]] = []
    scripts: list[Path] = []

    def run_ok(cmd: list[str], **_kw: Any) -> ex.CommandResult:
        recorded_cmds.append(cmd)
        argv_idx = cmd.index("--argv") + 1
        script = Path(json.loads(cmd[argv_idx])[0])
        scripts.append(script)
        assert script.is_file()
        content = script.read_text(encoding="utf-8")
        assert "CODEX_HOME=" in content
        unset_line = next(line for line in content.splitlines() if line.startswith("unset "))
        assert "CLAUDE_CODE_SESSION_ID" in unset_line
        assert "HC_TERMINAL_ID" not in unset_line
        assert "HC_SCOPE" not in unset_line
        return ex.CommandResult(returncode=0, stdout="", stderr="")

    spec = LaunchSpec(
        tool="codex",
        worktree=str(tmp_path),
        kickoff_path=str(tmp_path / "k.md"),
        label="Is200 launch",
        display=DISPLAY_HERDR,
    )
    ok = display_target.open(spec, ["codex", "--no-daemon", "hi"], run=run_ok, env={"CODEX_HOME": "/my/codex"})
    assert ok.launched is True
    assert ok.artifacts == ()
    assert recorded_cmds[0][:3] == ["herdr-app", "do", "tab.new"]
    assert "--name" in recorded_cmds[0]
    assert scripts[0].is_file()  # script deletes itself when the tab runs it
    scripts[0].unlink(missing_ok=True)

    failed_scripts: list[Path] = []

    def run_fail(cmd: list[str], **_kw: Any) -> ex.CommandResult:
        argv_idx = cmd.index("--argv") + 1
        failed_scripts.append(Path(json.loads(cmd[argv_idx])[0]))
        return ex.CommandResult(returncode=1, stdout="", stderr="herdr-app unavailable")

    bad = display_target.open(spec, ["codex", "--no-daemon", "hi"], run=run_fail, env={})
    assert bad.launched is False
    assert "herdr-app unavailable" in bad.message
    assert not failed_scripts[0].exists()


def test_display_none_fails_cleanly_without_herdr(tmp_path: Path) -> None:
    spec = LaunchSpec(tool="agy", worktree=str(tmp_path), kickoff_path=str(tmp_path / "k.md"), display=DISPLAY_NONE)
    res = display_target.open(spec, ["agy", "--prompt-interactive", "hi"], env={})
    assert res.launched is False
    assert "outside herdr" in res.message


def test_launch_session_codex_pending_and_failed_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kickoff = tmp_path / "fovea-kickoff.md"
    kickoff.write_text("hi", encoding="utf-8")
    env = LifecycleEnv(state_root=tmp_path / "state")
    monkeypatch.setenv("HC_TERMINAL_ID", "t9")

    pending_file = paths.worktree_state_dir(tmp_path, env.state_root) / "fovea-pending-launch.json"

    def fail_open(_spec: LaunchSpec, _argv: list[str]) -> DisplayResult:
        # Pending launch must exist before spawn.
        assert pending_file.is_file()
        return DisplayResult(launched=False, message="tab failed")

    monkeypatch.setattr(display_target, "open", fail_open)
    outcome = launch.launch_session(
        launcher="codex",
        worktree=tmp_path,
        kickoff_path=kickoff,
        label="test",
        env=env,
        workstream_id="ws-1",
        role="lead",
        purpose="implement",
    )
    assert outcome.result.launched is False
    assert not pending_file.exists()


def test_jump_codex_reasons_and_resume_join() -> None:
    resume = lambda tool, nid: f"{tool} resume {nid}"  # noqa: E731
    session = {"id": "codex-abc", "tool": "codex", "native_id": "abc", "state": "open", "cwd": "/repo"}
    no_herdr = jump.resolve(session, None, resume=resume, running="running", shared=False)
    assert "outside herdr" in no_herdr.reason
    assert "editor" in no_herdr.reason

    daemon = jump.resolve(session, None, resume=resume, running="running", shared=True)
    assert "shared daemon mode" in daemon.reason
    assert "fovea install" in daemon.reason

    term = TerminalFacts(terminal="t7", tool="codex", pid=99, argv=("codex", "resume", "abc"))
    found = join.join([session], {"codex-abc": "running"}, [term], core_id="c1", evidence={})
    assert len(found) == 1
    assert found[0].terminal == "t7"
    assert found[0].via == "process"

    flagged = TerminalFacts(terminal="t8", tool="codex", pid=100, argv=("codex", "--no-daemon", "resume", "abc"))
    found_flagged = join.join([session], {"codex-abc": "running"}, [flagged], core_id="c1", evidence={})
    assert len(found_flagged) == 1
    assert found_flagged[0].terminal == "t8"
    assert found_flagged[0].via == "process"


def test_panel_local_target_reports_codex_shared_daemon(monkeypatch: pytest.MonkeyPatch) -> None:
    from fovea.adapters.agent import codex as codex_agent
    from fovea.commands import panel as panel_cmd
    from fovea.commands import terminals as terminal_join
    from fovea.record.query import HostState

    session = {"id": "codex-shared", "tool": "codex", "native_id": "shared-1", "state": "open", "cwd": "/repo"}
    monkeypatch.setattr(panel_cmd.query, "load_host", lambda: HostState((session,), ()))
    monkeypatch.setattr(panel_cmd.shadows, "resolve", lambda host, tools=(): type("L", (), {"host": host, "row_of": lambda _s, i: i})())
    monkeypatch.setattr(terminal_join, "local_join", lambda *_a, **_kw: terminal_join.LocalJoin())
    monkeypatch.setattr(panel_cmd, "_state_check", lambda _locks: lambda _s: "running")
    monkeypatch.setattr(
        panel_cmd.AgentLocks,
        "codex",
        lambda _self: {"shared-1": codex_agent.Liveness(codex_agent.RUNNING, shared=True)},
    )
    target = panel_cmd._local_target("codex-shared")
    assert target is not None
    assert "shared daemon mode" in target.reason


def test_start_from_a_codex_daemon_session_opens_a_herdr_tab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "daemon-thread")
    monkeypatch.setattr(herdr, "require_core_id", lambda **_kw: "core")
    monkeypatch.setattr(launch.herdr_core, "window_open", lambda: True)
    specs: list[LaunchSpec] = []

    def launched(spec: LaunchSpec, _open: object) -> LaunchResult:
        specs.append(spec)
        return LaunchResult(tool="codex", launched=True, launcher_name="codex")

    monkeypatch.setattr(launch.codex_launcher, "launch", launched)
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("go", encoding="utf-8")

    launch.launch_session(
        launcher="codex", worktree=tmp_path, kickoff_path=kickoff, label="x", workstream_id="ws-1",
        env=LifecycleEnv(state_root=tmp_path / "state"),
    )

    assert [s.display for s in specs] == [DISPLAY_HERDR]


def test_a_codex_daemon_launch_reports_why_hc_could_not_be_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "daemon-thread")
    blocked = '{"error": {"message": "cannot open core lock: Read-only file system (os error 30)"}}'
    monkeypatch.setattr(herdr, "_run", lambda *_a, **_kw: ex.CommandResult(returncode=5, stdout="", stderr=blocked))
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("go", encoding="utf-8")

    outcome = launch.launch_session(
        launcher="codex", worktree=tmp_path, kickoff_path=kickoff, label="x", workstream_id="ws-1",
        env=LifecycleEnv(state_root=tmp_path / "state"),
    )

    assert outcome.result.launched is False
    assert "`hc server status` failed: cannot open core lock: Read-only file system" in outcome.result.message


def test_shell_cd_command_quotes_spaces_and_metacharacters() -> None:
    spaced = launch.shell_cd_command("manual=", Path("/tmp/my worktree $(touch pwned)"), "fovea takeover --here --kickoff")
    assert spaced == "manual=cd '/tmp/my worktree $(touch pwned)' && fovea takeover --here --kickoff"
    unsafe = launch.shell_cd_command("manual=", Path("/tmp/it's"), "fovea takeover --here --kickoff")
    assert unsafe.startswith("manual=fovea takeover --here --kickoff  # in /tmp/it's")


def test_agy_command_grants_exclude_merge() -> None:
    grants = agy_install.command_grants()
    assert "command(fovea phase)" in grants
    assert "command(fovea takeover)" in grants
    assert "command(fovea merge)" not in grants
    assert install_plan._grant_rejection("command(fovea phase)") is None
    assert install_plan._grant_rejection("command(fovea merge)") is not None
    assert install_plan._grant_rejection("command(fovea install)") is not None
    assert install_plan._grant_rejection("command(fovea drop)") is not None


def test_phase_refuses_plan_approval_when_unlinked_in_workstream_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import conftest
    from fovea.commands import phase as phase_cmd
    from fovea.lifecycle import session as session_lc
    from fovea.lifecycle import workstream as workstream_lc
    from fovea.record import files

    repo = conftest.make_repo(tmp_path / "repo")
    state = tmp_path / "state"
    monkeypatch.setenv("FOVEA_STATE_DIR", str(state))
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    env = LifecycleEnv(state_root=state)
    workstream_lc.create(
        repo,
        slug="manual start",
        tickets=[{"provider": "github", "id": "200"}],
        branch="main",
        origin="ticket",
        env=env,
    )
    session_lc.start(AgentSessionFacts(tool="agy", native_id="unlinked-1", cwd=str(repo)), env=env)
    kickoff = paths.worktree_state_dir(repo, state) / "fovea-kickoff.md"
    files.atomic_write_text(kickoff, "Step 1: kickoff", root=state)

    from argparse import Namespace

    args = Namespace(
        dir=str(repo),
        session="agy-unlinked-1",
        tool="agy",
        stage="WIP",
        plan_reviews=False,
        review=None,
        reviewer="",
        review_summary="",
        fixed=None,
        dismissed=None,
        deferred=None,
        findings=None,
        attn=True,
        cause="plan-approval",
        request="Approve?",
        effort="",
        holds_up="",
        ok=False,
        workstream="",
    )
    rc = phase_cmd.handle(args)
    assert rc == 1
    assert "fovea takeover --here --session agy-unlinked-1" in capsys.readouterr().err
    from fovea.record import query

    ws_after = query.read_workstream(repo)
    assert ws_after is not None and ws_after.record["stage"] == "plan"

    def _unreadable(_path: Path) -> dict[str, Any] | None:
        raise query.UnreadableRecord(repo / ".workstream.json", "bad json")

    with monkeypatch.context() as mp:
        mp.setattr(query, "read_workstream", _unreadable)
        assert phase_cmd.handle(args) == 1
        assert "cannot verify workstream record" in capsys.readouterr().err

    from fovea.commands import takeover as takeover_cmd

    take_args = Namespace(
        dir=str(repo),
        session="agy-unlinked-1",
        tool="agy",
        here=True,
        kickoff=True,
        launcher="",
        yes=True,
    )
    assert takeover_cmd.handle(take_args) == 0
    out = capsys.readouterr().out
    assert "role: lead" in out
    assert "Step 1: kickoff" in out

