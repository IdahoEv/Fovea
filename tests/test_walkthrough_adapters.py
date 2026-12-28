"""The reads behind a walkthrough: PR data through `gh`, and branch changes through git."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import git, make_repo
from fovea.adapters import exec as ex
from fovea.adapters.forge import github, github_pr
from fovea.adapters.worktree import diff


class Gh:
    def __init__(self, stdout: str, returncode: int = 0, stderr: str = "no pull requests found") -> None:
        self.result = ex.CommandResult(returncode, stdout, "" if returncode == 0 else stderr)
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> ex.CommandResult:
        self.calls.append(argv)
        return self.result


def view_payload() -> str:
    return json.dumps({
        "number": 8, "title": "T", "body": "B", "baseRefName": "main", "headRefName": "f", "baseRefOid": "b1",
        "headRefOid": "h1", "url": "u", "closingIssuesReferences": [{"number": 5, "url": "https://x/issues/5"}],
    })


def test_view_reads_a_numbered_pr_from_the_named_repo() -> None:
    gh = Gh(view_payload())
    pr = github_pr.view("o/r", "8", run=gh)
    assert (pr.number, pr.base, pr.head_oid, pr.closing) == (8, "main", "h1", ("https://x/issues/5",))
    assert gh.calls[0][:6] == ["gh", "pr", "view", "8", "--repo", "o/r"]


def test_view_without_a_number_asks_for_the_branch_pr() -> None:
    gh = Gh(view_payload())
    github_pr.view("o/r", run=gh)
    assert gh.calls[0][:4] == ["gh", "pr", "view", "--json"]


def test_a_missing_pr_is_an_error() -> None:
    with pytest.raises(github.ForgeError, match="no pull requests found"):
        github_pr.view("o/r", run=Gh("", returncode=1))


def test_files_joins_pages_and_tolerates_a_missing_patch() -> None:
    pages = [[{"filename": "a", "status": "removed", "additions": 0, "deletions": 2, "patch": "@@"}],
             [{"filename": "c", "status": "renamed", "previous_filename": "b"}]]
    first, second = github_pr.files("o/r", 8, run=Gh(json.dumps(pages)))
    assert (first.status, first.deletions, first.patch) == ("deleted", 2, "@@")
    assert (second.previous, second.patch) == ("b", "")


def test_contents_quotes_the_path_and_returns_none_when_absent() -> None:
    gh = Gh("text")
    assert github_pr.contents("o/r", "a b?.md", "h1", run=gh) == "text"
    assert gh.calls[0][-1] == "repos/o/r/contents/a%20b%3F.md?ref=h1"
    absent = Gh("", returncode=1, stderr="gh: Not Found (HTTP 404)")
    assert github_pr.contents("o/r", "a", "h1", run=absent) is None


def test_contents_reports_a_failed_read_rather_than_an_absent_file() -> None:
    with pytest.raises(github.ForgeError, match="HTTP 403"):
        github_pr.contents("o/r", "a", "h1", run=Gh("", returncode=1, stderr="gh: rate limit (HTTP 403)"))


def test_merge_base_is_read_from_the_compare_api() -> None:
    gh = Gh("abc\n")
    assert github_pr.merge_base("o/r", "b1", "h1", run=gh) == "abc"
    assert gh.calls[0][:3] == ["gh", "api", "repos/o/r/compare/b1...h1"]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = make_repo(tmp_path / "repo")
    (root / "old.txt").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    (root / "gone.txt").write_text("bye\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base files")
    git(root, "branch", "base")
    git(root, "mv", "old.txt", "new name.txt")
    git(root, "rm", "-q", "gone.txt")
    (root / "bin.dat").write_bytes(b"\0\1\2")
    git(root, "add", ".")
    git(root, "commit", "-qm", "change things", "-m", "because")
    return root


def test_changes_reports_status_counts_and_patch(repo: Path) -> None:
    found = {c.path: c for c in diff.changes(repo, "base")}
    assert set(found) == {"bin.dat", "gone.txt", "new name.txt"}
    assert (found["new name.txt"].status, found["new name.txt"].previous) == ("renamed", "old.txt")
    assert (found["gone.txt"].status, found["gone.txt"].deletions) == ("deleted", 1)
    assert "-bye" in found["gone.txt"].patch
    assert (found["bin.dat"].status, found["bin.dat"].additions) == ("added", -1)


def test_commit_messages_carry_subject_and_body(repo: Path) -> None:
    assert "change things" in diff.commit_messages(repo, "base") and "because" in diff.commit_messages(repo, "base")


def test_a_file_that_is_not_utf8_does_not_fail_the_diff(repo: Path) -> None:
    (repo / "latin.txt").write_bytes(b"caf\xe9\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "add latin-1")
    found = {c.path: c for c in diff.changes(repo, "base")}
    assert "+caf" in found["latin.txt"].patch
