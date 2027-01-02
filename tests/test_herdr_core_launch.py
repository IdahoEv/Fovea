"""Launching on a herdr core that has no app window."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import conftest
from fake_herdr import FakeHerdr
from fovea.adapters.launcher import display as display_target
from fovea.adapters.launcher import herdr_core, herdr_layout
from fovea.commands import launch
from fovea.contracts import DISPLAY_CORE, DISPLAY_HERDR, DISPLAY_NONE, DISPLAY_TERMINAL, LaunchSpec
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths

WORKSTREAM = "ws-0123456789ab"


@pytest.fixture
def herdr_fake(monkeypatch: pytest.MonkeyPatch) -> FakeHerdr:
    fake = FakeHerdr()
    monkeypatch.setattr(herdr_core, "_run", fake)
    monkeypatch.setattr("fovea.adapters.ui.herdr._run", fake)
    monkeypatch.setattr(display_target.shutil, "which", lambda cmd, path=None: f"/bin/{cmd}")
    return fake


def _space(space_id: str, name: str, folder: str, **extra: object) -> dict[str, object]:
    return {"id": space_id, "name": name, "folder": folder, "tabs": [{"id": "tb-old", "name": "", "root": {}}], **extra}


def _launch(tmp_path: Path, launcher: str = "codex") -> launch.LaunchOutcome:
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("go", encoding="utf-8")
    return launch.launch_session(
        launcher=launcher,
        worktree=tmp_path,
        kickoff_path=kickoff,
        label="[PLAN] Is279 Launch headless herdr sessions",
        env=LifecycleEnv(state_root=tmp_path / "state"),
        workstream_id=WORKSTREAM,
        role="lead",
        purpose="implement",
    )


def _pending(tmp_path: Path) -> Path:
    return paths.worktree_state_dir(tmp_path, tmp_path / "state") / "fovea-pending-launch.json"


@pytest.mark.parametrize("launcher", ["codex", "agy", "opencode", "codex-herdr", "agy-herdr"])
@pytest.mark.parametrize("env", [{}, {"HC_TERMINAL_ID": "t1"}, {"TERM_PROGRAM": "iTerm.app"}])
def test_core_without_a_window_takes_every_auto_and_herdr_launch(launcher: str, env: dict[str, str]) -> None:
    target = display_target.target_for(
        launcher, env=env, platform="darwin", herdr_running=lambda: True, window_open=lambda: False
    )
    assert target == DISPLAY_CORE


@pytest.mark.parametrize("launcher", ["codex", "agy", "opencode"])
def test_an_open_window_gets_a_tab(launcher: str) -> None:
    target = display_target.target_for(
        launcher, env={}, platform="linux", herdr_running=lambda: True, window_open=lambda: True
    )
    assert target == DISPLAY_HERDR


def test_without_herdr_the_old_targets_stand() -> None:
    gui = {"TERM_PROGRAM": "iTerm.app"}
    assert display_target.target_for("codex", env={}, platform="linux") == DISPLAY_NONE
    assert display_target.target_for("codex", env=gui, platform="darwin") == DISPLAY_TERMINAL
    assert display_target.target_for("opencode", env=gui, platform="darwin") == DISPLAY_TERMINAL


def test_core_only_launch_starts_a_detached_terminal_and_says_how_to_attach(
    tmp_path: Path, herdr_fake: FakeHerdr
) -> None:
    outcome = _launch(tmp_path)

    assert outcome.result.launched is True
    assert "hc attach t5" in outcome.result.message
    (command,) = herdr_fake.ran("hc", "run")
    assert {"--bg", "--no-parent", "--no-notify"} <= set(command)
    assert command[command.index("--cwd") + 1] == str(tmp_path)
    name = command[command.index("--name") + 1]
    assert name.startswith("is279-launch-headless-")
    assert len(name) <= 32
    assert f"fovea.workstream={WORKSTREAM}" in command
    script = Path(command[command.index("--") + 1])
    assert "codex --no-daemon" in script.read_text(encoding="utf-8")
    script.unlink()
    assert _pending(tmp_path).is_file()


def test_the_terminal_gets_a_tab_in_the_checkouts_space(tmp_path: Path, herdr_fake: FakeHerdr) -> None:
    herdr_fake.doc = {"spaces": [_space("sp-other", "", ""), _space("sp-repo", "mine", str(tmp_path))]}
    herdr_fake.conflicts = 1

    _launch(tmp_path)

    spaces = {s["id"]: s for s in herdr_fake.doc["spaces"]}
    assert len(spaces["sp-repo"]["tabs"]) == 2
    tab = spaces["sp-repo"]["tabs"][1]
    assert tab["root"]["id"] == tab["id"]
    assert tab["root"]["children"][0]["content"] == {"terminal": "t5"}
    (command,) = herdr_fake.ran("hc", "run")
    assert "herdr.space=sp-repo" in command
    assert f"herdr.tab={tab['id']}" in command


def test_a_project_space_is_preferred_and_remote_spaces_are_skipped() -> None:
    doc = {"spaces": [
        _space("sp-remote", "Fovea repo", "/repo", machine="vps"),
        _space("sp-folder", "x", "/repo"),
        _space("sp-named", "Fovea repo", "/elsewhere"),
    ]}
    assert herdr_layout.find_space(doc, "Fovea repo", ("/repo",)) == "sp-named"
    assert herdr_layout.find_space(doc, "Fovea other", ("/repo",)) == "sp-folder"
    assert herdr_layout.find_space(doc, "Fovea other", ("/nowhere",)) == ""


def test_a_missing_space_is_created(tmp_path: Path, herdr_fake: FakeHerdr) -> None:
    herdr_fake.doc = None

    _launch(tmp_path)

    (space,) = herdr_fake.doc["spaces"]
    assert space["name"] == f"Fovea {tmp_path.name}"
    assert space["folder"] == str(tmp_path)
    assert len(space["tabs"]) == 1


def test_an_unwritable_layout_leaves_the_session_running_and_says_so(
    tmp_path: Path, herdr_fake: FakeHerdr
) -> None:
    herdr_fake.doc_error = "needs_update"

    outcome = _launch(tmp_path)

    assert outcome.result.launched is True
    assert "not shown in the herdr app: needs_update" in outcome.result.message
    assert herdr_fake.ran("hc", "kill") == []


def test_an_open_window_opens_a_tab_as_before(tmp_path: Path, herdr_fake: FakeHerdr) -> None:
    herdr_fake.window = True

    outcome = _launch(tmp_path)

    assert outcome.result.launched is True
    assert herdr_fake.ran("hc", "run") == []
    (command,) = herdr_fake.ran("herdr-app", "do")
    Path(json.loads(command[command.index("--argv") + 1])[0]).unlink()


def test_no_herdr_and_no_terminal_gives_no_target(
    tmp_path: Path, herdr_fake: FakeHerdr, monkeypatch: pytest.MonkeyPatch
) -> None:
    herdr_fake.core = False
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)

    outcome = _launch(tmp_path)

    assert outcome.result.launched is False
    assert "no interactive terminal target" in outcome.result.message
    assert "hc server status" not in outcome.result.message
    assert not _pending(tmp_path).exists()


def test_a_failed_hc_run_discards_the_pending_launch_and_the_script(
    tmp_path: Path, herdr_fake: FakeHerdr
) -> None:
    herdr_fake.run_error = json.dumps({"error": {"message": "spawn_failed"}})

    outcome = _launch(tmp_path)

    assert outcome.result.launched is False
    assert "spawn_failed" in outcome.result.message
    assert not _pending(tmp_path).exists()
    (command,) = herdr_fake.ran("hc", "run")
    assert not Path(command[command.index("--") + 1]).exists()


def test_an_opencode_session_that_never_appears_has_its_terminal_and_tab_removed(
    tmp_path: Path, herdr_fake: FakeHerdr, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launch, "_session_visible", lambda *_a: False)

    outcome = _launch(tmp_path, "opencode")

    assert outcome.result.launched is False
    assert herdr_fake.ran("hc", "kill") == [["hc", "kill", "t5"]]
    assert herdr_fake.ran("hc", "rm") == [["hc", "rm", "t5"]]
    assert herdr_fake.doc["spaces"] == []


def test_opencode_runs_its_tui_in_the_core_terminal(
    tmp_path: Path, herdr_fake: FakeHerdr, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launch, "_session_visible", lambda *_a: True)
    worktree = conftest.make_repo(tmp_path / "repo")

    outcome = _launch(worktree, "opencode")

    assert outcome.session_id.startswith("opencode-ses_fovea")
    (command,) = herdr_fake.ran("hc", "run")
    script = Path(command[command.index("--") + 1])
    assert "opencode --session" in script.read_text(encoding="utf-8")
    script.unlink()


@pytest.mark.parametrize(
    ("label", "expected"),
    [("[TALK] Ünï côde!", "n-c-de-abc123"), ("", "fovea-abc123"), ("x" * 60, "x" * 25 + "-abc123")],
)
def test_terminal_names_fit_hc(label: str, expected: str) -> None:
    spec = LaunchSpec(tool="codex", worktree="/w", kickoff_path="k", label=label, launch_id="abc123def456")
    assert herdr_core.terminal_name(spec) == expected


def test_a_bare_layouts_project_folder_counts_as_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()
    main, worktree = tmp_path / "main", tmp_path / "Is1-x"
    monkeypatch.setattr(launch.git, "main_worktree", lambda _cwd: str(main))
    monkeypatch.setattr(launch.git, "repo_slug", lambda _cwd: "me/repo")

    spec = launch._with_space(LaunchSpec(tool="codex", worktree=str(worktree), kickoff_path="k"))

    assert spec.space_folders == (str(main), str(tmp_path), str(worktree))
    assert spec.space_name == "Fovea repo"
