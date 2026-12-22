"""Tests for remote-URL slug parsing and base-ref resolution in the git worktree adapter."""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

import pytest

from fovea.adapters.worktree.git import (
    BaseRefError,
    NoMainCheckoutError,
    base_ref,
    default_branch,
    delete_remote_branch,
    main_worktree,
    slug_from_remote_url,
)


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("git@github.com:IdahoEv/Fovea.git", "IdahoEv/Fovea"),
        ("https://github.com/IdahoEv/Fovea.git", "IdahoEv/Fovea"),
        ("https://github.com/IdahoEv/Fovea", "IdahoEv/Fovea"),
        ("ssh://git@github.com/acme/widget.git", "acme/widget"),
        ("", ""),
    ],
)
def test_slug_from_remote_url(url: str, slug: str) -> None:
    assert slug_from_remote_url(url) == slug


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _repo(path: Path, *, commit: bool) -> Path:
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "T")
    if commit:
        (path / "f.txt").write_text("x", encoding="utf-8")
        _git(path, "add", ".")
        _git(path, "commit", "-q", "-m", "base")
    return path


def test_base_ref_returns_local_default_branch_when_it_has_a_commit(tmp_path: Path) -> None:
    assert base_ref(_repo(tmp_path / "r", commit=True)) == "refs/heads/main"


def test_base_ref_raises_when_default_branch_does_not_resolve(tmp_path: Path) -> None:
    with pytest.raises(BaseRefError, match="main"):
        base_ref(_repo(tmp_path / "r", commit=False))


def test_base_ref_ignores_a_tag_named_like_the_default_branch(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "r", commit=True)
    _git(repo, "tag", "main")
    _git(repo, "branch", "-m", "main", "other")
    with pytest.raises(BaseRefError):
        base_ref(repo)


def test_base_ref_rejects_a_remote_tracking_ref_that_is_not_a_commit(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "r", commit=False)
    tree = subprocess.run(["git", "write-tree"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    _git(repo, "update-ref", "refs/remotes/origin/main", tree)
    with pytest.raises(BaseRefError):
        base_ref(repo)


@pytest.mark.parametrize(
    ("refs", "expected"),
    [
        (["refs/remotes/origin/master"], "master"),
        (["refs/heads/master"], "master"),
        (["refs/remotes/origin/master", "refs/heads/trunk"], "master"),
        (["refs/heads/main/topic", "refs/heads/master"], "master"),
        (["refs/heads/trunk"], "main"),
    ],
)
def test_default_branch_without_origin_head(tmp_path: Path, refs: list[str], expected: str) -> None:
    repo = _repo(tmp_path / "r", commit=True)
    _git(repo, "checkout", "-q", "--detach")
    _git(repo, "branch", "-q", "-D", "main")
    for ref in refs:
        _git(repo, "update-ref", ref, "HEAD")
    assert default_branch(repo) == expected


@pytest.mark.parametrize("layout", ["project/.git", "project/.bare", "widget.git"])
def test_main_worktree_raises_for_a_bare_repo_without_a_default_checkout(
    tmp_path: Path, layout: str
) -> None:
    source = _repo(tmp_path / "source", commit=True)
    bare = tmp_path / layout
    bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(source), str(bare)], check=True, capture_output=True)
    directories = [bare, bare.parent] if layout == "project/.git" else [bare]

    project = bare.parent if bare.name in (".git", ".bare") else bare.parent / bare.name.removesuffix(".git")
    for directory in directories:
        with pytest.raises(NoMainCheckoutError) as raised:
            main_worktree(directory)
        message = str(raised.value)
        assert "no checkout of the default branch (main)" in message
        assert f"git -C {bare.resolve()}" in message
        assert f"worktree add {project / 'main'} main" in message


def test_main_worktree_refuses_an_unsupported_bare_name_without_a_suggested_command(tmp_path: Path) -> None:
    source = _repo(tmp_path / "source", commit=True)
    bare = tmp_path / "widget.repo"
    subprocess.run(["git", "clone", "-q", "--bare", str(source), str(bare)], check=True, capture_output=True)
    with pytest.raises(NoMainCheckoutError) as raised:
        main_worktree(bare)
    message = str(raised.value)
    assert "no checkout of the default branch (main)" in message
    assert "git -C" not in message
    assert not (tmp_path / "widget.repo" / "main").exists()


def test_main_worktree_raises_outside_a_git_repository(tmp_path: Path) -> None:
    with pytest.raises(NoMainCheckoutError, match="not inside a git repository"):
        main_worktree(tmp_path)


def test_main_worktree_suggests_a_tracked_command_for_a_remote_only_bare_repo(tmp_path: Path) -> None:
    source = _repo(tmp_path / "source", commit=True)
    bare = tmp_path / "widget.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    _git(bare, "remote", "add", "origin", str(source))
    _git(bare, "fetch", "-q", "origin")
    with pytest.raises(NoMainCheckoutError) as raised:
        main_worktree(bare)
    message = str(raised.value)
    assert "no checkout of the default branch (main)" in message
    assert "--track -b main" in message and "origin/main" in message
    command = message.split("`")[1]
    subprocess.run(shlex.split(command), check=True, capture_output=True)
    assert main_worktree(bare) == str((bare.parent / bare.name.removesuffix(".git") / "main").resolve())


def test_main_worktree_names_the_missing_default_branch_for_a_bare_repo_without_refs(
    tmp_path: Path,
) -> None:
    bare = tmp_path / "widget.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    with pytest.raises(NoMainCheckoutError) as raised:
        main_worktree(bare)
    message = str(raised.value)
    assert "no default branch (main)" in message
    assert "push or fetch" in message
    assert "worktree add" not in message


def test_main_worktree_uses_a_non_main_default_branch_in_a_bare_repo(tmp_path: Path) -> None:
    source = _repo(tmp_path / "source", commit=True)
    _git(source, "branch", "-m", "trunk")
    project = tmp_path / "project"
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(source), str(project / ".git")], check=True, capture_output=True
    )
    with pytest.raises(NoMainCheckoutError) as raised:
        main_worktree(project)
    assert "worktree add" in str(raised.value) and " trunk" in str(raised.value)

    trunk = project / "trunk"
    _git(project / ".git", "worktree", "add", "-q", str(trunk), "trunk")
    assert main_worktree(project) == str(trunk.resolve())
    assert main_worktree(trunk) == str(trunk.resolve())


def test_main_worktree_prefers_the_default_branch_checkout_in_a_bare_repo(tmp_path: Path) -> None:
    source = _repo(tmp_path / "source", commit=True)
    project = tmp_path / "project"
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(source), str(project / ".git")], check=True, capture_output=True
    )
    other = project / "other"
    main = project / "main"
    _git(project / ".git", "worktree", "add", "-q", "-b", "other", str(other), "main")
    _git(project / ".git", "worktree", "add", "-q", str(main), "main")

    assert main_worktree(project) == str(main.resolve())


def test_default_branch_reads_bare_head_through_git_config_grammar(tmp_path: Path) -> None:
    source = _repo(tmp_path / "source", commit=True)
    _git(source, "branch", "-m", "trunk")
    project = tmp_path / "project"
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(source), str(project / ".git")], check=True, capture_output=True
    )
    _git(project / ".git", "config", "core.bare", "yes")
    trunk = project / "trunk"
    _git(project / ".git", "worktree", "add", "-q", str(trunk), "trunk")

    assert default_branch(project) == "trunk"
    assert main_worktree(project) == str(trunk.resolve())


def test_default_branch_falls_back_when_bare_head_names_an_absent_branch(tmp_path: Path) -> None:
    source = _repo(tmp_path / "source", commit=True)
    project = tmp_path / "project"
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(source), str(project / ".git")], check=True, capture_output=True
    )
    _git(project / ".git", "symbolic-ref", "HEAD", "refs/heads/master")
    main = project / "main"
    _git(project / ".git", "worktree", "add", "-q", str(main), "main")

    assert default_branch(project) == "main"
    assert main_worktree(project) == str(main.resolve())


def _remote_with_branch(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = _repo(tmp_path / "r", commit=True)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True, capture_output=True)
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "checkout", "-q", "-b", "feat")
    _git(repo, "push", "-q", "origin", "feat")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    return repo, origin, head


def test_delete_remote_branch_only_at_keeps_a_branch_that_moved(tmp_path: Path) -> None:
    repo, origin, head = _remote_with_branch(tmp_path)
    (repo / "g.txt").write_text("y", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "follow-up")
    _git(repo, "push", "-q", "origin", "feat")
    assert delete_remote_branch(repo, "feat", only_at=head)
    assert subprocess.run(["git", "rev-parse", "--verify", "-q", "refs/heads/feat"], cwd=origin).returncode == 0


def test_delete_remote_branch_only_at_deletes_the_proven_head(tmp_path: Path) -> None:
    repo, origin, head = _remote_with_branch(tmp_path)
    assert delete_remote_branch(repo, "feat", only_at=head) == ""
    assert subprocess.run(["git", "rev-parse", "--verify", "-q", "refs/heads/feat"], cwd=origin).returncode != 0
