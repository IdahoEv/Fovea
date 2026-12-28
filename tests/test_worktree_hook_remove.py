"""Claude Code's `WorktreeRemove` hook: what it removes and what it keeps."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import git
from test_worktree_hook import project_config, run_hook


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


@pytest.mark.parametrize(("extra", "removed"), [({}, True), ({"workstream_id": "ws-9"}, False)])
def test_remove_ignores_only_the_callers_own_unlinked_record(
    extra: dict[str, str], removed: bool, repo: Path, state_root: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    target = Path(run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="topic")[1].strip())
    record = {"id": "claude-abc", "tool": "claude", "cwd": str(target), **extra}
    (state_root / "sessions").mkdir(parents=True, exist_ok=True)
    (state_root / "sessions" / "claude-abc.json").write_text(json.dumps(record), encoding="utf-8")
    other = {"cwd": str(repo), "worktree_path": str(target)}
    assert run_hook(monkeypatch, capsys, "remove", **other, session_id="someone-else")[0] != 0
    assert (run_hook(monkeypatch, capsys, "remove", **other, session_id="abc")[0] == 0) is removed
    assert target.exists() is not removed


@pytest.mark.parametrize("fovea", [True, False])
def test_remove_keeps_a_branch_the_hook_did_not_create(
    fovea: bool, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if fovea:
        project_config(repo)
        git(repo, "add", ".fovea")
        git(repo, "commit", "-q", "-m", "config")
    branch = "release" if fovea else "worktree-release"
    git(repo, "branch", branch)
    target = run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="release")[1].strip()
    assert run_hook(monkeypatch, capsys, "remove", cwd=str(repo), worktree_path=target)[0] == 0
    assert git(repo, "branch", "--list", branch) != ""


@pytest.mark.parametrize(("leftover", "removed"), [("", True), ("work.txt", False)])
def test_remove_is_not_blocked_by_a_seeded_link(
    leftover: str, removed: bool, repo: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    project_config(repo)
    git(repo, "add", ".fovea")
    git(repo, "commit", "-q", "-m", "config")
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "exclude").write_text(".claude/\n", encoding="utf-8")
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.local.json").write_text("{}", encoding="utf-8")
    target = Path(run_hook(monkeypatch, capsys, "create", cwd=str(repo), name="topic")[1].strip())
    assert (target / ".claude").is_symlink()
    if leftover:
        (target / leftover).write_text("w\n", encoding="utf-8")
    code = run_hook(monkeypatch, capsys, "remove", cwd=str(repo), worktree_path=str(target))[0]
    assert (code == 0) is removed and target.exists() is not removed
    assert (target / ".claude").is_symlink() is not removed
    assert (repo / ".claude" / "settings.local.json").is_file()
