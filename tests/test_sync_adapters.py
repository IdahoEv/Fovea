"""Unit tests for the `fovea sync` adapter seams: `gh` argv shape and git default-branch parsing."""

from __future__ import annotations

import subprocess
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git


def test_gh_default_branch_passes_the_slug_positionally() -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_: object) -> ex.CommandResult:
        calls.append(argv)
        return ex.CommandResult(0, "develop\n", "")

    assert forge.default_branch("acme/widget", run=run) == "develop"
    assert calls[0][:4] == ["gh", "repo", "view", "acme/widget"]
    assert "--repo" not in calls[0]


def test_gh_default_branch_omits_an_empty_slug() -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_: object) -> ex.CommandResult:
        calls.append(argv)
        return ex.CommandResult(0, "main\n", "")

    assert forge.default_branch("", run=run) == "main"
    assert calls[0][:3] == ["gh", "repo", "view"]


def test_gh_default_branch_is_empty_when_gh_fails() -> None:
    def run(argv: list[str], **_: object) -> ex.CommandResult:
        return ex.CommandResult(1, "", "unknown flag: --repo")

    assert forge.default_branch("acme/widget", run=run) == ""


def test_remote_default_branch_reads_ls_remote_symref(
    tmp_path: Path, monkeypatch,
) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_: object) -> ex.CommandResult:
        calls.append(argv)
        return ex.CommandResult(0, "ref: refs/heads/develop\tHEAD\n" + "0" * 40 + "\tHEAD\n", "")

    monkeypatch.setattr(git.ex, "run", run)
    assert git.remote_default_branch(tmp_path) == "develop"
    assert calls[0][1:] == ["ls-remote", "--symref", "origin", "HEAD"]


def test_remote_default_branch_is_empty_without_a_symref(tmp_path: Path, monkeypatch) -> None:
    def run(argv: list[str], **_: object) -> ex.CommandResult:
        return ex.CommandResult(1, "", "fatal: could not read from remote repository")

    monkeypatch.setattr(git.ex, "run", run)
    assert git.remote_default_branch(tmp_path) == ""


def test_operation_kind_is_empty_outside_a_repository(tmp_path: Path) -> None:
    assert git.operation_kind(tmp_path) == ""


def test_operation_kind_sees_a_merge_in_progress(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for argv in (
        ["git", "init", "-q", "-b", "main"],
        ["git", "config", "user.email", "t@example.com"],
        ["git", "config", "user.name", "T"],
        ["git", "config", "commit.gpgsign", "false"],
    ):
        subprocess.run(argv, cwd=repo, check=True, capture_output=True)
    (repo / "f.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "checkout", "-q", "-b", "side"], cwd=repo, check=True, capture_output=True)
    (repo / "f.txt").write_text("side\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "side"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "f.txt").write_text("main\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "main"], cwd=repo, check=True, capture_output=True)
    merged = subprocess.run(["git", "merge", "side"], cwd=repo, capture_output=True, text=True)

    assert merged.returncode != 0
    assert git.operation_kind(repo) == "merge"
