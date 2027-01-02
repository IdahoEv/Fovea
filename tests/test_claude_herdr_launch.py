"""Claude Code launched from a herdr terminal with no launcher chosen runs interactively."""

from __future__ import annotations

import argparse
import json
import shlex
from pathlib import Path

import pytest

from fake_herdr import FakeHerdr
from fovea.adapters.launcher import display as display_target
from fovea.adapters.launcher import herdr_core
from fovea.commands import handoff, launch, runtime, start
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths


@pytest.fixture
def herdr_fake(monkeypatch: pytest.MonkeyPatch) -> FakeHerdr:
    fake = FakeHerdr()
    monkeypatch.setattr(herdr_core, "_run", fake)
    monkeypatch.setattr("fovea.adapters.ui.herdr._run", fake)
    monkeypatch.setattr(display_target.shutil, "which", lambda cmd, path=None: f"/bin/{cmd}")
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    return fake


def _launcher(repo: Path, explicit: str = "", tool: str = "claude") -> str:
    args = argparse.Namespace(launcher=explicit, tool=tool, session="")
    return start._launcher(args, runtime.settings_for(repo))


def _launch(repo: Path, tmp_path: Path, permission_mode: str = "default") -> launch.LaunchOutcome:
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("go", encoding="utf-8")
    return launch.launch_session(
        launcher=_launcher(repo),
        worktree=repo,
        kickoff_path=kickoff,
        label="[PLAN] x",
        env=LifecycleEnv(state_root=tmp_path / "state"),
        permission_mode=permission_mode,
    )


def _script(herdr_fake: FakeHerdr) -> str:
    if herdr_fake.window:
        (command,) = herdr_fake.ran("herdr-app", "do")
        path = Path(json.loads(command[command.index("--argv") + 1])[0])
    else:
        (command,) = herdr_fake.ran("hc", "run")
        path = Path(command[command.index("--") + 1])
    text = path.read_text(encoding="utf-8")
    path.unlink()
    return text


def _claude_argv(script: str) -> list[str]:
    return shlex.split(script[script.index("\nexec ") + len("\nexec ") :])


def _configure(tmp_path: Path, launcher: str) -> None:
    config = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"launch:\n  launcher: {launcher}\n", encoding="utf-8")


@pytest.mark.parametrize("window", [True, False])
def test_the_default_claude_launch_is_interactive(
    repo: Path, tmp_path: Path, herdr_fake: FakeHerdr, window: bool
) -> None:
    herdr_fake.window = window

    outcome = _launch(repo, tmp_path)

    assert outcome.result.launched is True
    assert ("hc attach t5" in outcome.result.message) is not window
    assert _claude_argv(_script(herdr_fake)) == ["/bin/claude", "--name", "[PLAN] x", "go"]


def test_the_interactive_launch_keeps_the_permission_mode(
    repo: Path, tmp_path: Path, herdr_fake: FakeHerdr
) -> None:
    _launch(repo, tmp_path, "plan")

    assert _claude_argv(_script(herdr_fake))[3:] == ["--permission-mode", "plan", "go"]


@pytest.mark.parametrize(("explicit", "configured"), [("bg", ""), ("", "bg")])
def test_a_chosen_bg_launcher_stays_bg(
    repo: Path, tmp_path: Path, herdr_fake: FakeHerdr, explicit: str, configured: str
) -> None:
    if configured:
        _configure(tmp_path, configured)

    assert _launcher(repo, explicit) == "bg"


@pytest.mark.parametrize("case", ["outside herdr", "core silent"])
def test_without_a_herdr_terminal_the_default_is_unchanged(
    herdr_fake: FakeHerdr, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    if case == "outside herdr":
        monkeypatch.delenv("HC_TERMINAL_ID")
    else:
        herdr_fake.core = False

    assert launch.claude_default("bg") == "bg"
    assert launch.claude_default("none") == "none"


def test_another_callers_none_default_is_left_alone(repo: Path, herdr_fake: FakeHerdr) -> None:
    assert _launcher(repo, tool="") == "none"


def test_a_handoff_to_claude_is_interactive_unless_bg_is_chosen(
    repo: Path, tmp_path: Path, herdr_fake: FakeHerdr
) -> None:
    for caller in ("codex", "claude"):
        default = handoff._launcher("claude", "", str(repo), caller)
        assert launch.tool_for_launcher(default) == "claude"
        assert default != "bg"
    assert handoff._launcher("claude", "bg", str(repo), "claude") == "bg"

    _configure(tmp_path, "bg")

    assert handoff._launcher("claude", "", str(repo), "claude") == "bg"


def test_the_interactive_launcher_is_not_a_command_line_choice(herdr_fake: FakeHerdr) -> None:
    assert launch.claude_default("bg") not in launch.LAUNCHER_CHOICES


def test_a_failed_interactive_launch_discards_the_pending_launch(
    repo: Path, tmp_path: Path, herdr_fake: FakeHerdr
) -> None:
    herdr_fake.run_error = "spawn_failed"

    outcome = _launch(repo, tmp_path)

    assert outcome.result.launched is False
    assert "spawn_failed" in outcome.result.message
    state = paths.worktree_state_dir(repo, tmp_path / "state")
    assert not (state / "fovea-pending-launch.json").exists()
