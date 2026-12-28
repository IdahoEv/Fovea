"""Claude Code's `WorktreeCreate`/`WorktreeRemove` hooks and where new worktrees go."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from conftest import git
from fovea import cli, hook


def run_hook(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], verb: str, **payload: str
) -> tuple[int, str, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = cli.main(["worktree", "hook", verb])
    out = capsys.readouterr()
    return code, out.out, out.err


def project_config(repo: Path, text: str = "naming:\n  chain:\n    mode: all\n") -> None:
    (repo / ".fovea").mkdir(exist_ok=True)
    (repo / ".fovea" / "config.yaml").write_text(text, encoding="utf-8")


def user_config(tmp_path: Path, text: str) -> None:
    folder = tmp_path / "xdg-config" / "fovea"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.yaml").write_text(text, encoding="utf-8")


def test_create_in_a_fovea_repo_goes_beside_the_main_checkout(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project_config(repo)
    (repo / ".env").write_text("A=1\n", encoding="utf-8")
    code, out, _ = run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="adr-cycle")
    target = repo.parent / "adr-cycle"
    assert code == 0 and out == f"{target}\n"
    assert git(target, "branch", "--show-current") == "adr-cycle"
    assert (target / ".env").is_symlink()


def test_create_from_a_linked_worktree_goes_beside_the_main_checkout(
    repo: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project_config(repo)
    code, out, _ = run_hook(monkeypatch, capsys, "create", cwd=str(worktree), name="agent-a1")
    assert code == 0 and out == f"{repo.parent / 'agent-a1'}\n"


def test_an_open_workstream_marks_the_repo_as_fovea_used(
    repo: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (state_root / "open").mkdir(parents=True)
    (state_root / "open" / "ws-1.json").write_text('{"id": "ws-1", "repo": "acme/widget"}', encoding="utf-8")
    code, out, _ = run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="adr-cycle")
    assert code == 0 and out == f"{repo.parent / 'adr-cycle'}\n"


def test_create_elsewhere_reproduces_claudes_default(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / ".gitignore").write_text(".env\nother\n", encoding="utf-8")
    (repo / ".worktreeinclude").write_text(".env\nREADME.md\nloose.txt\n", encoding="utf-8")
    (repo / ".env").write_text("A=1\n", encoding="utf-8")
    (repo / "other").write_text("o\n", encoding="utf-8")
    (repo / "loose.txt").write_text("l\n", encoding="utf-8")
    code, out, _ = run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="team/topic")
    target = repo / ".claude" / "worktrees" / "team+topic"
    assert code == 0 and out == f"{target}\n"
    assert git(target, "branch", "--show-current") == "worktree-team+topic"
    assert (target / ".env").read_text(encoding="utf-8") == "A=1\n" and not (target / ".env").is_symlink()
    assert not (target / "other").exists() and not (target / "loose.txt").exists()
    assert run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="team/topic")[:2] == (0, f"{target}\n")


@pytest.mark.parametrize(
    ("config", "directory"),
    [
        ('naming:\n  worktree:\n    template: "wt-{desc}"\n', "wt-adr-cycle"),
        ("naming:\n  worktree:\n    form: snake\n", "adr_cycle"),
        ('naming:\n  branch:\n    template: "b-{desc}"\n', "b-adr-cycle"),
        ('naming:\n  worktree:\n    template: "{key}"\n', "ADR-Cycle"),
    ],
)
def test_custom_naming_settings_name_the_directory(
    config: str, directory: str, repo: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    user_config(tmp_path, config)
    code, out, _ = run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="ADR-Cycle")
    assert code == 0 and out == f"{repo.parent / directory}\n"
    assert git(repo.parent / directory, "branch", "--show-current") == "ADR-Cycle"


def test_wm_add_follows_the_custom_template_unless_named(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project_config(repo, 'naming:\n  worktree:\n    template: "wt-{desc}"\n')
    add = ["worktree", "add", "--base", "main", "--dir", str(repo)]
    assert cli.main([*add, "one"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == str(repo.parent / "wt-one")
    assert cli.main([*add, "two", "--name", "Given"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == str(repo.parent / "Given")


def test_create_refuses_the_main_checkouts_branch_and_non_repos(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project_config(repo)
    code, out, err = run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="main")
    assert code != 0 and out == "" and "main" in err
    code, out, _ = run_hook(monkeypatch, capsys, "create", cwd=str(tmp_path), name="x")
    assert code != 0 and out == ""


def test_remove_drops_a_clean_worktree_and_its_merged_branch(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="topic")[1]
    target = Path(out.strip())
    assert run_hook(monkeypatch, capsys, "remove", cwd=str(repo), worktree_path=str(target))[0] == 0
    assert not target.exists()
    assert git(repo, "branch", "--list", "worktree-topic") == ""


def test_remove_keeps_a_dirty_worktree_and_an_unmerged_branch(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project_config(repo)
    git(repo, "add", ".fovea")
    git(repo, "commit", "-q", "-m", "config")
    target = Path(run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="topic")[1].strip())
    (target / "new.txt").write_text("n\n", encoding="utf-8")
    assert run_hook(monkeypatch, capsys, "remove", cwd=str(repo), worktree_path=str(target))[0] != 0
    assert target.exists()

    git(target, "add", ".")
    git(target, "commit", "-q", "-m", "work")
    assert run_hook(monkeypatch, capsys, "remove", cwd=str(repo), worktree_path=str(target))[0] == 0
    assert not target.exists()
    assert git(repo, "branch", "--list", "topic") != ""


@pytest.mark.parametrize(("event", "verb"), [("WorktreeCreate", "create"), ("WorktreeRemove", "remove")])
def test_fovea_hook_forwards_worktree_events_to_the_cli(
    event: str, verb: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr("os.execvp", lambda _file, argv: calls.append(list(argv)))
    hook.main([event], stdin=io.StringIO("{}"), os_env={})
    assert calls == [["fovea", "worktree", "hook", verb]]


def test_both_events_are_registered_for_claude() -> None:
    root = Path(__file__).resolve().parent.parent
    hooks = json.loads((root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    for event in ("WorktreeCreate", "WorktreeRemove"):
        assert hooks[event][0]["hooks"][0]["command"] == f"fovea-hook {event}"
