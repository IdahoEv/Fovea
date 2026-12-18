"""Known-project registration and unlinked-worktree discovery (ADR index B12)."""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from conftest import git, make_repo
from fovea import cli, hook
from fovea.adapters.worktree import git as git_adapter
from fovea.commands import discovery
from fovea.commands.settings_resolver import SettingsResolver
from fovea.record import paths, query
from fovea.record.query import HostState, WorkstreamEntry


def _bare_project(tmp_path: Path) -> Path:
    source = make_repo(tmp_path / "source")
    project = tmp_path / "project"
    git(tmp_path, "clone", "-q", "--bare", str(source), str(project / ".git"))
    git(project / ".git", "worktree", "add", "-q", str(project / "main"), "main")
    return project


def registered(state_root: Path) -> set[str]:
    return set(query.read_projects(state_root).get("projects", {}))


def snapshot_worktrees(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    capsys.readouterr()
    assert cli.main(["snapshot", "--host-json"]) == 0
    return list(json.loads(capsys.readouterr().out)["unlinked_worktrees"])


def test_any_command_registers_the_repo_it_runs_in(
    state_root: Path, worktree: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(worktree)
    assert cli.main(["list", "--no-refresh"]) == 0
    assert registered(state_root) == {str((repo / ".git").resolve())}


def test_a_command_outside_any_repo_registers_nothing(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["list", "--no-refresh"]) == 0
    assert registered(state_root) == set()


def test_a_hook_registers_its_repo_without_spawning_git(
    state_root: Path, worktree: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spawned: list[Any] = []

    def refuse(args: Any, *a: Any, **kw: Any) -> None:
        spawned.append(args)
        raise AssertionError(f"hook spawned {args!r}")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    payload = {"session_id": "s-1", "cwd": str(worktree), "hook_event_name": "Stop"}
    assert hook.main(["Stop"], stdin=io.StringIO(json.dumps(payload)), os_env=dict(os.environ)) == 0
    assert not capsys.readouterr().err
    assert spawned == []
    assert registered(state_root) == {str((repo / ".git").resolve())}


def test_plain_layout_lists_only_unrecorded_worktrees(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path / "repo")
    git(repo, "checkout", "-q", "-b", "dev")
    deploy = tmp_path / "deploy"
    git(repo, "worktree", "add", "-q", str(deploy), "main")
    forgotten = tmp_path / "Is8-forgotten"
    git(repo, "worktree", "add", "-q", "-b", "Is8-forgotten", str(forgotten))
    recorded = tmp_path / "Is9-recorded"
    git(repo, "worktree", "add", "-q", "-b", "Is9-recorded", str(recorded))
    (recorded / paths.WORKSTREAM_FILENAME).write_text("{}", encoding="utf-8")
    monkeypatch.chdir(repo)

    found = snapshot_worktrees(capsys)

    assert found == [
        {"path": str(forgotten), "branch": "Is8-forgotten", "repo": str((repo / ".git").resolve()),
         "project": "acme/widget"}
    ]


def test_bare_layout_excludes_the_main_checkout(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _bare_project(tmp_path)
    git(project / ".git", "worktree", "add", "-q", "-b", "Is3-thing", str(project / "Is3-thing"))
    monkeypatch.chdir(project / "main")

    found = snapshot_worktrees(capsys)

    assert [(w["path"], w["branch"], w["repo"]) for w in found] == [
        (str(project / "Is3-thing"), "Is3-thing", str((project / ".git").resolve()))
    ]


def test_a_bare_repositorys_default_branch_is_read_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _bare_project(tmp_path)
    git(project / ".git", "worktree", "add", "-q", "-b", "Is3-thing", str(project / "Is3-thing"))
    asked: list[str] = []
    real = git_adapter.default_branch
    monkeypatch.setattr(git_adapter, "default_branch", lambda cwd, *a: asked.append(str(cwd)) or real(cwd, *a))
    host = HostState(sessions=({"id": "claude-1", "cwd": str(project / "main")},), workstreams=())
    resolver = SettingsResolver()

    for _ in range(2):
        found = discovery.unlinked_worktrees(host, root=tmp_path, default_branch=resolver.default_branch)

    assert [w["branch"] for w in found] == ["Is3-thing"]
    assert asked == [str((project / ".git").resolve())]


def test_repos_named_by_records_are_scanned_and_vanished_repos_skipped(state_root: Path, tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = tmp_path / "Is4-x"
    git(repo, "worktree", "add", "-q", "-b", "Is4-x", str(wt))
    state_root.mkdir(parents=True)
    paths.projects_path(state_root).write_text(
        json.dumps({"schema_version": 0, "projects": {str(tmp_path / "gone" / ".git"): {}}}), encoding="utf-8"
    )
    host = HostState(sessions=({"id": "claude-1", "cwd": str(repo)},), workstreams=())

    found = discovery.unlinked_worktrees(host, root=state_root)

    assert [w["path"] for w in found] == [str(wt)]


def test_indexed_workstream_worktrees_are_not_unlinked(state_root: Path, repo: Path, worktree: Path) -> None:
    host = HostState(sessions=(), workstreams=(WorkstreamEntry("ws-000000000001", str(worktree), "ok", {}),))
    assert discovery.unlinked_worktrees(host, root=state_root) == []


def test_legacy_chain_only_worktrees_are_not_unlinked(state_root: Path, tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = tmp_path / "Is5-legacy"
    git(repo, "worktree", "add", "-q", "-b", "Is5-legacy", str(wt))
    gitdir = paths.git_dir(wt)
    assert gitdir is not None
    (gitdir / "chain").write_text("7\n8\n", encoding="utf-8")
    host = HostState(sessions=({"id": "claude-1", "cwd": str(repo)},), workstreams=())

    assert discovery.unlinked_worktrees(host, root=state_root) == []


def test_an_explicit_dir_target_is_registered_from_outside_its_repo(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert cli.main(["worktree", "list", "--dir", str(repo)]) == 0
    assert registered(state_root) == {str((repo / ".git").resolve())}
