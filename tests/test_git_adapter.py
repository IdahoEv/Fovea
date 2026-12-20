"""Tests for remote-URL slug parsing and base-ref resolution in the git worktree adapter."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from fovea.adapters.worktree.git import (
    BaseRefError,
    bare_without_default_checkout,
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


@pytest.mark.parametrize("layout", ["project/.git", "widget.git"])
def test_main_worktree_has_no_fallback_for_a_bare_repo_without_a_checkout(
    tmp_path: Path, layout: str
) -> None:
    source = _repo(tmp_path / "source", commit=True)
    bare = tmp_path / layout
    bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(source), str(bare)], check=True, capture_output=True)

    assert main_worktree(bare) == ""
    assert bare_without_default_checkout(bare) == str(bare.resolve())
    if layout == "project/.git":
        assert main_worktree(bare.parent) == ""
        assert bare_without_default_checkout(bare.parent) == str(bare.resolve())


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
    assert bare_without_default_checkout(project) == ""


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
