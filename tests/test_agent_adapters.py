"""Claude and OpenCode running checks, launchers, the shared launch flow, and `fovea takeover` (ADR-0004/5/9)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fovea import cli
from fovea.adapters.agent import claude, opencode
from fovea.adapters.exec import CommandResult
from fovea.adapters.launcher import claude as claude_launcher
from fovea.adapters.launcher import opencode as opencode_launcher
from fovea.commands import launch, runtime
from fovea.contracts import AgentSessionFacts, LaunchResult, LaunchSpec, StopResult
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query


def runner(responses: dict[str, CommandResult]) -> Any:
    def run(argv: list[str], **_: Any) -> CommandResult:
        for prefix, result in responses.items():
            if " ".join(argv).startswith(prefix):
                return result
        raise AssertionError(f"unexpected command {argv}")

    return run


def ok(stdout: str = "") -> CommandResult:
    return CommandResult(0, stdout, "")


def test_claude_running_state_uses_process_file_pid_and_start_time(state_root: Path) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    me = os.getpid()
    (sessions / f"{me}.json").write_text(
        json.dumps({"pid": me, "sessionId": "live", "procStart": "Mon Nov 30 10:00:00 2026"}), encoding="utf-8"
    )
    same_start = runner({"ps": ok("Mon  Nov 30 10:00:00 2026\n"), "claude agents": ok("[]")})
    assert claude.running_state("live", env=env, run=same_start) == "running"

    reused_pid = runner({"ps": ok("Tue Dec  1 09:00:00 2026\n"), "claude agents": ok("[]")})
    assert claude.running_state("live", env=env, run=reused_pid) == "not_running"

    background = runner({"claude agents": ok(json.dumps([{"sessionId": "bg1", "pid": 1}]))})
    assert claude.running_state("bg1", env=env, run=background) == "running"
    assert claude.running_state("gone", env=env, run=background) == "not_running"

    broken = runner({"claude agents": CommandResult(1, "", "boom")})
    assert claude.running_state("gone", env=env, run=broken) == "unknown"


def test_claude_hook_payload_and_end_reasons(state_root: Path) -> None:
    facts = claude.facts_from_payload(
        {"session_id": "s", "cwd": "/w", "source": "resume", "transcript_path": "/t.jsonl", "reason": "x"},
        {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]},
    )
    assert (facts.tool, facts.native_id, facts.cwd, facts.entry, facts.transcript_path) == (
        "claude", "s", "/w", "resume", "/t.jsonl",
    )
    assert [claude.end_reason(r) for r in ("clear", "prompt_input_exit", "logout", "other")] == [
        "clear", "exit", "exit", "unknown",
    ]
    assert claude.parse_hook_payload("") == {} and claude.parse_hook_payload("[1]") == {}


def test_opencode_session_in_a_removed_directory_is_looked_up_by_id(tmp_path: Path) -> None:
    gone = str(tmp_path / "removed-worktree")
    deleted = runner({"opencode session export ses_x": CommandResult(1, "", "Session not found: ses_x")})
    assert opencode.running_state("ses_x", gone, run=deleted) == "removed"
    assert opencode.running_state("ses_x", gone, run=runner({"opencode session export ses_x": ok("{}")})) == "unknown"
    down = runner({"opencode session export ses_x": CommandResult(1, "", "connection refused")})
    assert opencode.running_state("ses_x", gone, run=down) == "unknown"
    assert opencode.running_state("ses_x", gone, caller_native_id="ses_x", run=deleted) == "running"


def test_opencode_running_state_from_session_list(tmp_path: Path) -> None:
    listing = json.dumps(
        [
            {"id": "ses_old", "directory": str(tmp_path), "time": {"updated": 1}},
            {"id": "ses_new", "directory": str(tmp_path), "time": {"updated": 5}},
            {"id": "ses_elsewhere", "directory": "/other", "time": {"updated": 9}},
        ]
    )
    run = runner({"opencode session list": ok(listing)})
    assert opencode.listed_native_ids(str(tmp_path), run) == ["ses_new", "ses_old"]
    assert opencode.running_state("ses_gone", str(tmp_path), run=run) == "removed"
    assert opencode.running_state("ses_new", str(tmp_path), caller_native_id="ses_new", run=run) == "running"
    assert opencode.running_state("ses_old", str(tmp_path), caller_native_id="ses_new", run=run) == "unknown"
    failing = runner({"opencode session list": CommandResult(1, "", "no server")})
    assert opencode.running_state("ses_new", str(tmp_path), run=failing) == "unknown"


def test_launcher_argv(tmp_path: Path) -> None:
    spec = LaunchSpec(tool="claude", worktree=str(tmp_path), kickoff_path="k", label="[PLAN] Is7 add widget",
                      native_id="1111", permission_mode="plan")
    assert claude_launcher.argv(spec, "go") == [
        "claude", "--bg", "--name", "[PLAN] Is7 add widget", "--permission-mode", "plan", "go",
    ]
    oc = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path="k", label="Is7", native_id="ses_x")
    assert opencode_launcher.argv(oc, "go") == ["opencode", "run", "--session", "ses_x", "--title", "Is7", "go"]


def test_opencode_launch_sets_pwd_and_tells_the_session_its_id(tmp_path: Path) -> None:
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("Run `fovea prompt kickoff`.", encoding="utf-8")
    seen: dict[str, Any] = {}

    def spawn(argv: list[str], **kwargs: Any) -> Any:
        seen.update(argv=argv, **kwargs)
        return SimpleNamespace(pid=42)

    spec = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path=str(kickoff), label="Is7",
                      native_id="ses_foveaabc", log_path=str(tmp_path / "launch.log"))
    result = opencode_launcher.launch(spec, spawn=spawn)
    assert result.launched and result.native_id == "ses_foveaabc"
    assert seen["cwd"] == str(tmp_path) and seen["env"]["PWD"] == str(tmp_path)
    assert seen["argv"][:4] == ["opencode", "run", "--session", "ses_foveaabc"]
    assert seen["argv"][-1].startswith("Your Fovea session ID is `opencode-ses_foveaabc`")
    assert "fovea prompt kickoff --session opencode-ses_foveaabc" in seen["argv"][-1]
    assert seen["argv"][-1].endswith("Run `fovea prompt kickoff`.")
    assert opencode_launcher.assign_native_id().startswith("ses_fovea")


@pytest.fixture
def ws(state_root: Path, worktree: Path) -> dict[str, Any]:
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=LifecycleEnv(),
    )


def test_claude_launch_leaves_linking_to_the_session_start_hook(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("Run `fovea prompt kickoff`.", encoding="utf-8")
    seen: dict[str, Any] = {}

    def fake_launch(spec: LaunchSpec) -> LaunchResult:
        gitdir = paths.git_dir(worktree)
        assert gitdir is not None
        seen["pending"] = json.loads((gitdir / "fovea-pending-launch.json").read_text(encoding="utf-8"))
        seen["native_id"] = spec.native_id
        return LaunchResult(tool="claude", launched=True, launcher_name="bg")

    monkeypatch.setattr(claude_launcher, "launch", fake_launch)
    env = LifecycleEnv()
    outcome = launch.launch_session(
        launcher="bg", worktree=worktree, kickoff_path=kickoff, label="Is7", env=env,
        workstream_id=ws["id"], role="lead", purpose="implement",
    )
    assert seen["pending"]["tool"] == "claude" and seen["pending"]["role"] == "lead" and seen["native_id"] == ""
    assert outcome.result.launched and outcome.session_id == "" and not outcome.linked
    assert query.list_sessions() == []

    started = session_lc.start_from_pending(
        AgentSessionFacts(tool="claude", native_id="spare-chosen", cwd=str(worktree)), env=env
    )
    rec = started.record
    assert rec["workstream_id"] == ws["id"] and rec["role"] == "lead" and rec["purpose"] == "implement"
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None and not (gitdir / "fovea-pending-launch.json").exists()


def test_opencode_launch_links_its_assigned_session_at_once(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        opencode_launcher, "launch",
        lambda spec: LaunchResult(tool="opencode", launched=True, launcher_name="opencode", native_id=spec.native_id),
    )
    outcome = launch.launch_session(
        launcher="opencode", worktree=worktree, kickoff_path=kickoff, label="Is7", env=LifecycleEnv(),
        workstream_id=ws["id"], role="lead", purpose="implement",
    )
    assert outcome.linked and outcome.session_id.startswith("opencode-ses_fovea")
    rec = query.read_session(outcome.session_id)
    assert rec is not None and rec["role"] == "lead" and rec["workstream_id"] == ws["id"]


def test_failed_launch_discards_pending_file(ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        opencode_launcher, "launch",
        lambda spec: LaunchResult(tool="opencode", launched=False, launcher_name="opencode", message="no opencode"),
    )
    outcome = launch.launch_session(
        launcher="opencode", worktree=worktree, kickoff_path=kickoff, label="Is7", env=LifecycleEnv(),
        workstream_id=ws["id"], role="lead",
    )
    assert not outcome.result.launched
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None and not (gitdir / "fovea-pending-launch.json").exists()


def test_takeover_here_makes_caller_lead_and_demotes_old(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(
        AgentSessionFacts(tool="opencode", native_id="ses_old", cwd=str(worktree)), env=env,
        declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"},
    )
    session_lc.start(AgentSessionFacts(tool="claude", native_id="new", cwd=str(worktree)), env=env)
    monkeypatch.setattr("fovea.adapters.agent.opencode.listed_native_ids", lambda cwd, run=None: ["ses_old"])

    rc = cli.main(["takeover", "--here", "--session", "claude-new", "--dir", str(worktree)])
    out = capsys.readouterr()
    assert rc == 3 and "can't tell" in out.err

    rc = cli.main(["takeover", "--here", "--yes", "--session", "claude-new", "--dir", str(worktree)])
    assert rc == 0
    old = query.read_session("opencode-ses_old")
    new = query.read_session("claude-new")
    assert old is not None and new is not None
    assert (old["state"], old["end_reason"], old["role"]) == ("ended", "replaced", "helper")
    assert new["role"] == "lead" and new["workstream_id"] == ws["id"]


def test_takeover_with_no_launcher_prints_kickoff(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["takeover", "--launcher", "none", "--dir", str(worktree)])
    out = capsys.readouterr().out
    assert rc == 0 and "fovea-kickoff-takeover.md" in out


def test_takeover_here_by_current_lead_keeps_caller_open(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="me", cwd=str(worktree)), env=env,
        declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"},
    )
    rc = cli.main(["takeover", "--here", "--yes", "--session", "claude-me", "--dir", str(worktree)])
    me = query.read_session("claude-me")
    assert rc == 0 and me is not None
    assert (me["state"], me["role"]) == ("open", "lead")


def test_claude_running_state_unknown_when_pid_alive_but_start_unreadable(state_root: Path) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    run = runner({"ps": CommandResult(1, "", "boom"), "claude agents": ok("[]")})
    result = claude.running_state(
        "x", pid=os.getpid(), process_started_at="Mon Nov 30 10:00:00 2026", env=env, run=run
    )
    assert result == "unknown"


def test_claude_stop_session_prefers_claude_rm_before_sigterm(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    proc_file = sessions / "4242.json"
    proc_file.write_text(
        json.dumps({
            "pid": 4242,
            "sessionId": "b8e3f716-4f92-4dad-a024-32c923107f12",
            "jobId": "b8e3f716",
            "kind": "bg",
            "procStart": "Mon Nov 30 10:00:00 2026",
        }),
        encoding="utf-8",
    )
    alive = {4242}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in alive)
    seen_argv: list[list[str]] = []
    signals: list[tuple[int, int]] = []

    def run(argv: list[str], **_: Any) -> CommandResult:
        seen_argv.append(argv)
        if argv == ["claude", "rm", "b8e3f716"]:
            alive.discard(4242)
            proc_file.unlink(missing_ok=True)
            return ok()
        if argv[:2] == ["claude", "agents"]:
            return ok("[]")
        raise AssertionError(f"unexpected command {argv}")

    res = claude.stop_session(
        "b8e3f716-4f92-4dad-a024-32c923107f12",
        pid=4242,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="claude_rm")
    assert signals == []
    assert ["claude", "rm", "b8e3f716"] in seen_argv


def test_claude_stop_session_falls_back_to_verified_pid_sigterm(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    alive = {5150}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in alive)
    signals: list[tuple[int, int]] = []

    def fake_kill(p: int, sig: int) -> None:
        signals.append((p, sig))
        if sig == signal.SIGTERM:
            alive.discard(p)

    run = runner({
        "claude rm interactive-1": CommandResult(1, "", "No session matching 'interactive-1'"),
        "ps": ok("Mon  Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "interactive-1",
        pid=5150,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=fake_kill,
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="sigterm")
    assert signals == [(5150, signal.SIGTERM)]


def test_claude_stop_session_refuses_sigterm_on_pid_reuse_or_unverified_start(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 6060)
    signals: list[tuple[int, int]] = []

    reused_run = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": ok("Tue Dec  1 09:00:00 2026\n"),
    })
    reused = claude.stop_session(
        "stale-1",
        pid=6060,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=reused_run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not reused.stopped and reused.detail == "pid_reused"
    assert signals == []

    no_recorded_start = claude.stop_session(
        "stale-2",
        pid=6060,
        process_started_at="",
        env=env,
        run=reused_run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not no_recorded_start.stopped and no_recorded_start.detail == "unverified_pid"
    assert signals == []

    unreadable_ps = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": CommandResult(1, "", "ps failed"),
    })
    unreadable = claude.stop_session(
        "stale-3",
        pid=6060,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=unreadable_ps,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not unreadable.stopped and unreadable.detail == "unverified_pid"
    assert signals == []


def test_claude_stop_session_reports_still_running_when_sigterm_ignored(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 7070)
    signals: list[tuple[int, int]] = []
    run = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "stuck",
        pid=7070,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "still_running"
    assert signals == [(7070, signal.SIGTERM)]


def test_opencode_stop_session_never_kills_shared_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "kill", lambda *_: (_ for _ in ()).throw(AssertionError("os.kill called")))
    assert opencode.stop_session("ses_abc") == StopResult(stopped=False, detail="shared_server")
    probe = runtime.OpenCodeProbe()
    rec = {
        "id": "opencode-ses_abc",
        "tool": "opencode",
        "native_id": "ses_abc",
        "process": {"pid": 9999, "started_at": "Mon Nov 30 10:00:00 2026"},
    }
    assert probe.stop_session(rec) == StopResult(stopped=False, detail="shared_server")


def test_claude_stop_session_sigterms_a_process_known_only_from_its_session_file(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "6262.json").write_text(
        json.dumps({
            "pid": 6262,
            "sessionId": "interactive-fallback",
            "procStart": "Mon Nov 30 10:00:00 2026",
        }),
        encoding="utf-8",
    )
    alive = {6262}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in alive)
    signals: list[tuple[int, int]] = []

    def fake_kill(pid: int, sig: int) -> None:
        signals.append((pid, sig))
        alive.discard(pid)

    run = runner({
        "claude rm": CommandResult(1, "", "No session matching"),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session("interactive-fallback", env=env, run=run, kill=fake_kill, sleep=lambda _: None)
    assert res == StopResult(stopped=True, method="sigterm")
    assert signals == [(6262, signal.SIGTERM)]


def test_claude_stop_session_sigterms_when_claude_rm_leaves_the_process_running(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "4243.json").write_text(
        json.dumps({
            "pid": 4243,
            "sessionId": "bg-survivor",
            "jobId": "job9",
            "procStart": "Mon Nov 30 10:00:00 2026",
        }),
        encoding="utf-8",
    )
    alive = {4243}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in alive)
    signals: list[tuple[int, int]] = []
    ps_calls = {"n": 0}

    def run(argv: list[str], **_: Any) -> CommandResult:
        if argv == ["claude", "rm", "job9"]:
            return ok()
        if argv[:3] == ["ps", "-o", "lstart="]:
            ps_calls["n"] += 1
            return ok("Mon Nov 30 10:00:00 2026\n")
        if argv[:2] == ["claude", "agents"]:
            return ok("[]")
        raise AssertionError(f"unexpected command {argv}")

    res = claude.stop_session(
        "bg-survivor",
        pid=4243,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: (signals.append((p, s)), alive.discard(p)),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="sigterm")
    assert signals == [(4243, signal.SIGTERM)]
    assert ps_calls["n"] <= claude._RM_POLLS + 2


def test_claude_stop_session_keeps_a_survivor_after_rm_when_a_later_pid_is_reused(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "4243.json").write_text(
        json.dumps({
            "pid": 4243,
            "sessionId": "two-candidates",
            "procStart": "Mon Nov 30 10:00:00 2026",
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in {4243, 5150})

    def run(argv: list[str], **_: Any) -> CommandResult:
        if argv[:2] == ["claude", "rm"]:
            return ok()
        if argv[:3] == ["ps", "-o", "lstart="]:
            start = "Mon Nov 30 10:00:00 2026\n" if argv[-1] == "4243" else "Tue Dec  1 09:00:00 2026\n"
            return ok(start)
        if argv[:2] == ["claude", "agents"]:
            return ok("[]")
        raise AssertionError(f"unexpected command {argv}")

    res = claude.stop_session(
        "two-candidates",
        pid=5150,
        process_started_at="Tue Dec  1 09:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: None,
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "still_running"


def test_claude_stop_session_does_not_trust_claude_rm_over_a_live_uncertain_pid(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 5050)
    run = runner({
        "claude rm": ok(),
        "ps": CommandResult(1, "", "ps timed out"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "live-unverifiable",
        pid=5050,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: (_ for _ in ()).throw(AssertionError("must not signal an unverified pid")),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=False, detail="unverified_pid")


def test_claude_stop_session_reports_still_running_after_rm_when_sigterm_is_ignored(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 7071)
    run = runner({
        "claude rm": ok(),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "rm-then-stuck",
        pid=7071,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: None,
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "still_running"


def test_claude_stop_session_accepts_claude_rm_when_the_process_exits_after_the_budget(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    alive = {"checks": 0}

    def exiting(pid: int) -> bool:
        if pid != 4243:
            return False
        alive["checks"] += 1
        return alive["checks"] <= claude._RM_POLLS + 1

    monkeypatch.setattr(claude, "pid_alive", exiting)
    signals: list[tuple[int, int]] = []
    run = runner({
        "claude rm": ok(),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "slow-rm",
        pid=4243,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="claude_rm")
    assert signals == []


def test_claude_stop_session_rereads_background_sessions_while_polling(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: False)
    fetches = {"n": 0}

    def run(argv: list[str], **_: Any) -> CommandResult:
        if argv == ["claude", "rm", "bg-done"]:
            return ok()
        if argv == ["claude", "agents", "--json"]:
            fetches["n"] += 1
            listed = [{"sessionId": "bg-done"}] if fetches["n"] == 1 else []
            return ok(json.dumps(listed))
        raise AssertionError(f"unexpected command {argv}")

    res = claude.stop_session(
        "bg-done",
        pid=4400,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: (_ for _ in ()).throw(AssertionError("must not signal a removed session")),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="claude_rm")


def test_claude_stop_session_reports_permission_denied(state_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 6161)
    run = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })

    def denied(_: int, __: int) -> None:
        raise PermissionError

    res = claude.stop_session(
        "denied",
        pid=6161,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=denied,
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "permission_denied"


def test_claude_stop_session_never_signals_its_own_pid(state_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: True)
    signals: list[tuple[int, int]] = []
    res = claude.stop_session(
        "me",
        pid=os.getpid(),
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=runner({"claude rm": CommandResult(1, "", "No session")}),
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "unverified_pid"
    assert signals == []


def test_claude_stop_session_waits_past_one_second_for_the_pid_to_die(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    alive = {"value": True, "polls": 0}

    def slow_exit(pid: int) -> bool:
        if pid != 5151 or not alive["value"]:
            return False
        alive["polls"] += 1
        return alive["polls"] <= 20

    monkeypatch.setattr(claude, "pid_alive", slow_exit)
    run = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "slow",
        pid=5151,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: None,
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="sigterm")


def test_claude_stop_session_treats_a_hung_claude_command_as_unverifiable(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 4343)
    signals: list[tuple[int, int]] = []

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        if argv[:2] == ["claude", "rm"]:
            return ok()
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout") or 0)

    res = claude.stop_session(
        "hung",
        pid=4343,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=False, detail="unverified_pid")
    assert signals == []


def test_claude_stop_session_bounds_rm_polling_by_wall_clock(state_root: Path) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    fetches = {"n": 0}

    def run(argv: list[str], **_: Any) -> CommandResult:
        if argv == ["claude", "rm", "slow-bg"]:
            return ok()
        if argv == ["claude", "agents", "--json"]:
            fetches["n"] += 1
            return ok(json.dumps([{"sessionId": "slow-bg"}]))
        raise AssertionError(f"unexpected command {argv}")

    # A probe slower than the wait budget ends the loop instead of repeating.
    ticks = iter([0.0, 10.0])
    claude.stop_session("slow-bg", env=env, run=run, sleep=lambda _: None, clock=lambda: next(ticks))
    assert fetches["n"] == 1
