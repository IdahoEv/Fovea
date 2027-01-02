"""`fovea handoff`: the lead passes its workstream to a launched agent, keeping it if that fails."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import SYSTEM_PATH
from fakes import install_fakes
from fovea import cli
from fovea.commands import handoff as handoff_cmd
from fovea.contracts import AgentSessionFacts, DisplayResult, LaunchResult, LaunchSpec
from fovea.lifecycle import attention
from fovea.lifecycle import handoff as handoff_lc
from fovea.lifecycle import lead as lifecycle_lead
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query, store
from fovea.settings.layers import load_context

OLD = "claude-old"


@pytest.fixture
def ws(state_root: Path, worktree: Path) -> dict[str, Any]:
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=LifecycleEnv(),
    )


@pytest.fixture
def lead(ws: dict[str, Any], worktree: Path) -> str:
    env = LifecycleEnv()
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="old", cwd=str(worktree), transcript_path="/t/old.jsonl"),
        env=env,
        declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"},
    )
    attention.raise_session(OLD, cause="question", request="Which parser?", env=env)
    return OLD


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    install_fakes(bin_dir)
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), SYSTEM_PATH]))
    monkeypatch.setenv("FAKE_CLAUDE_STATE", str(tmp_path / "claude.json"))
    monkeypatch.setenv("FAKE_GH_STATE", str(tmp_path / "gh.json"))


@pytest.fixture
def summary(tmp_path: Path) -> Path:
    path = tmp_path / "summary.md"
    path.write_text("Stopped after the parser; tests pass.\n", encoding="utf-8")
    return path


def run(worktree: Path, summary: Path, *extra: str, agent: str = "claude", caller: str = OLD) -> int:
    return cli.main(
        ["handoff", agent, "--summary-file", str(summary), "--session", caller, "--dir", str(worktree), *extra]
    )


def session(sid: str) -> dict[str, Any]:
    record = query.read_session(sid)
    assert record is not None
    return record


def assert_still_lead() -> None:
    old = session(OLD)
    assert (old["state"], old["role"]) == ("open", "lead")
    assert "handoff_to" not in old


def test_handoff_swaps_the_lead_and_passes_the_summary(
    lead: str, fake_claude: None, worktree: Path, summary: Path, state_root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(worktree, summary) == 0
    out = capsys.readouterr().out
    old = session(lead)
    assert (old["state"], old["end_reason"], old["role"]) == ("ended", "replaced", "helper")
    assert all(entry.get("cleared_at") for entry in old["attention"])
    (new,) = [s for s in query.list_sessions() if s["id"] != lead]
    assert new["role"] == "lead" and "handoff_from" not in new
    assert new["id"] in out

    state_dir = paths.worktree_state_dir(worktree, state_root)
    kickoff = (state_dir / "fovea-kickoff-handoff.md").read_text(encoding="utf-8")
    saved = state_dir / "fovea-handoff-summary.md"
    assert str(saved) in kickoff and "/t/old.jsonl" in kickoff and "github#7" in kickoff
    assert saved.read_text(encoding="utf-8") == summary.read_text(encoding="utf-8")


def test_resumed_old_lead_is_a_helper(
    lead: str, fake_claude: None, worktree: Path, summary: Path
) -> None:
    assert run(worktree, summary) == 0
    resumed = session_lc.reconcile(lead, env=LifecycleEnv(), clear_attention=False)
    assert resumed.demoted and resumed.record["role"] == "helper"


def test_failed_launch_keeps_the_old_lead(
    lead: str, worktree: Path, summary: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "fovea.adapters.launcher.claude.launch",
        lambda spec: LaunchResult(tool="claude", launched=False, launcher_name="bg", message="boom"),
    )
    assert run(worktree, summary) == 1
    assert "boom" in capsys.readouterr().err
    assert_still_lead()
    assert not (paths.worktree_state_dir(worktree, state_root) / "fovea-pending-launch.json").exists()


def test_unaccepted_handoff_times_out_and_a_late_session_stays_helper(
    lead: str, worktree: Path, summary: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(handoff_cmd, "ACCEPT_WAIT_SECONDS", 0)
    monkeypatch.setattr(
        "fovea.adapters.launcher.claude.launch",
        lambda spec: LaunchResult(tool="claude", launched=True, launcher_name="bg", message="job abc"),
    )
    assert run(worktree, summary) == 1
    err = capsys.readouterr().err
    assert "did not accept" in err and "job abc" in err
    assert_still_lead()

    env = LifecycleEnv()
    late = AgentSessionFacts(tool="claude", native_id="late", cwd=str(worktree))
    session_lc.start_from_pending(late, env=env)
    assert "no longer open" in handoff_lc.accept("claude-late", env=env)
    assert session("claude-late")["role"] == "helper"
    assert_still_lead()


def test_accept_is_ignored_for_a_session_without_a_handoff(lead: str) -> None:
    assert handoff_lc.accept(lead, env=LifecycleEnv()) == ""


@pytest.mark.parametrize("variable", ["FOVEA_REVIEW_RUNNER", "CLAUDE_CODE_REMOTE"])
def test_unattended_and_remote_callers_are_refused(
    lead: str, worktree: Path, summary: Path, variable: str, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(variable, "true")
    assert run(worktree, summary) == 1
    assert "fovea takeover" in capsys.readouterr().err
    assert_still_lead()


def test_subagents_and_non_leads_are_refused(
    lead: str, ws: dict[str, Any], worktree: Path, summary: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = LifecycleEnv()
    for native, extra in (("sub", {"parent_id": lead}), ("helper", {})):
        session_lc.start(
            AgentSessionFacts(tool="claude", native_id=native, cwd=str(worktree)), env=env,
            declaration={"workstream_id": ws["id"], "role": "helper", "purpose_source": "launcher", **extra},
        )
        assert run(worktree, summary, caller=f"claude-{native}") == 1
        assert "fovea takeover" in capsys.readouterr().err
    assert_still_lead()


@pytest.mark.parametrize(("used", "resets_in", "code"), [(100, 600, 1), (100, -600, 0), (99, 600, 0)])
def test_exhausted_quota_is_refused(
    lead: str, fake_claude: None, worktree: Path, summary: Path, used: int, resets_in: int, code: int
) -> None:
    window = {"used_percentage": used, "resets_at": int(time.time()) + resets_in}
    store.write_reading(lead, {"quota": {"5h": window}})
    assert run(worktree, summary) == code


@pytest.mark.parametrize(
    ("agent", "extra"), [("claude", ["--launcher", "none"]), ("codex", ["--launcher", "bg"])]
)
def test_launcher_must_launch_the_named_agent(
    lead: str, worktree: Path, summary: Path, agent: str, extra: list[str]
) -> None:
    assert run(worktree, summary, *extra, agent=agent) == 1
    assert_still_lead()


def test_a_configured_launcher_of_none_is_honoured(
    lead: str, worktree: Path, summary: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_dir = Path(os.environ["XDG_CONFIG_HOME"]) / "fovea"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text("launch:\n  launcher: none\n", encoding="utf-8")
    assert run(worktree, summary) == 1
    assert "launcher 'none'" in capsys.readouterr().err
    assert_still_lead()


@pytest.mark.parametrize(("agent", "launcher"), [("claude", "bg"), ("codex", "codex")])
def test_linux_claude_default_allows_handoff_to_the_named_agent(
    worktree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str, launcher: str,
) -> None:
    context = load_context(
        worktree=worktree, xdg_config_home=tmp_path / "xdg-config", calling_tool="claude", platform="linux",
    )
    monkeypatch.setattr(handoff_cmd.runtime, "settings_for", lambda *args, **kwargs: context)
    assert handoff_cmd._launcher(agent, "", str(worktree), "claude") == launcher


def test_empty_summary_is_refused(lead: str, worktree: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty.md"
    empty.write_text("\n", encoding="utf-8")
    assert run(worktree, empty) == 1
    assert_still_lead()


def launch_that(monkeypatch: pytest.MonkeyPatch, then: Callable[[], None]) -> None:
    """Stand in for the claude launcher, running `then` as the launched session."""

    def launch(spec: object) -> LaunchResult:
        then()
        return LaunchResult(tool="claude", launched=True, launcher_name="bg")

    monkeypatch.setattr("fovea.adapters.launcher.claude.launch", launch)
    monkeypatch.setattr(handoff_cmd, "ACCEPT_WAIT_SECONDS", 0)
    monkeypatch.setattr(handoff_cmd, "SWAP_GRACE_SECONDS", 0)


def start_launched(worktree: Path, tool: str = "claude") -> str:
    facts = AgentSessionFacts(tool=tool, native_id="new", cwd=str(worktree))
    session_lc.start_from_pending(facts, env=LifecycleEnv())
    return f"{tool}-new"


def test_a_claim_without_the_role_swap_is_not_reported_as_success(
    lead: str, worktree: Path, summary: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(lifecycle_lead, "assign_role", lambda *args, **kwargs: None)
    launch_that(monkeypatch, lambda: handoff_lc.accept(start_launched(worktree), env=LifecycleEnv()))
    assert run(worktree, summary) == 1
    assert "no longer lead" in capsys.readouterr().err


def test_a_superseded_handoff_is_not_reported_as_success(
    lead: str, worktree: Path, summary: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    launch_that(monkeypatch, lambda: handoff_lc.open_handoff(lead, "other", env=LifecycleEnv()))
    assert run(worktree, summary) == 1
    assert "You are still lead" in capsys.readouterr().err


def test_a_handoff_whose_waiter_died_cannot_be_claimed(
    lead: str, ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    waiter = subprocess.Popen([sys.executable, "-c", ""])
    waiter.wait()
    monkeypatch.setattr(os, "getpid", lambda: waiter.pid)
    handoff_lc.open_handoff(lead, "abc", env=env)
    session_lc.prepare_launch(
        worktree, tool="claude", env=env, workstream_id=ws["id"], role="helper", launch_id="abc",
        handoff_from=lead,
    )
    assert "no longer open" in handoff_lc.accept(start_launched(worktree), env=env)
    assert (session(lead)["state"], session(lead)["role"]) == ("open", "lead")


def test_handoff_to_a_herdr_terminal_prints_how_to_attach(
    lead: str, worktree: Path, summary: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def launch(spec: object) -> LaunchResult:
        handoff_lc.accept(start_launched(worktree), env=LifecycleEnv())
        return LaunchResult(
            tool="claude", launched=True, launcher_name="bg", message="attach with: hc attach t5", terminal="t5"
        )

    monkeypatch.setattr("fovea.adapters.launcher.claude.launch", launch)
    assert run(worktree, summary) == 0
    out = capsys.readouterr().out
    assert out.index("handed off to claude-new") < out.index("hc attach t5")


@pytest.mark.parametrize("agent", ["codex", "opencode"])
def test_a_launched_session_accepts_from_its_kickoff(
    lead: str, worktree: Path, summary: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], agent: str,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    old_fovea = bin_dir / "fovea"
    old_fovea.write_text("#!/bin/sh\nexit 91\n", encoding="utf-8")
    old_fovea.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), SYSTEM_PATH]))

    def open_display(spec: LaunchSpec, argv: list[str]) -> DisplayResult:
        native_id = spec.native_id or "new"
        facts = AgentSessionFacts(tool=agent, native_id=native_id, cwd=str(worktree))
        new = session_lc.start_from_pending(facts, env=LifecycleEnv()).record["id"]
        kickoff = argv[-1]
        if agent == "opencode":
            command = shlex.split(kickoff.split("run step 1 as `", 1)[1].split("`", 1)[0])
            assert command[-2:] == ["--session", new]
        else:
            step = kickoff.split("1. Run `", 1)[1].split("`", 1)[0]
            command = [*shlex.split(step), "--session", new]
        result = subprocess.run(
            command, cwd=worktree, capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr
        assert f"handoff: accepted from {lead}" in result.stdout
        return DisplayResult(launched=True)

    monkeypatch.setattr("fovea.adapters.launcher.display.open", open_display)
    launcher = "opencode-headless" if agent == "opencode" else "codex"
    assert run(worktree, summary, "--launcher", launcher, agent=agent) == 0
    (new,) = [record for record in query.list_sessions() if record["id"] != lead]
    assert f"handed off to {new['id']}" in capsys.readouterr().out
    assert (new["role"], session(lead)["end_reason"]) == ("lead", "replaced")
