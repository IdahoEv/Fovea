"""`fovea walkthrough plan|diff|nav`."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from conftest import git, make_repo
from fovea import cli
from fovea.adapters.forge import github, github_pr
from fovea.adapters.tracker import github as github_tracker
from fovea.contracts import FileChange, TicketFact


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    rc = cli.main(["walkthrough", *args])
    out = capsys.readouterr()
    return rc, out.out + out.err


@pytest.fixture
def repo(state_root: Path, tmp_path: Path) -> Path:
    root = make_repo(tmp_path / "repo")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    git(root, "switch", "-qc", "feature")
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (root / "AAA.md").write_text("doc\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "add two files")
    return root


def test_local_plan_lists_steps_in_tree_order_and_leaves_the_tree_clean(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = run(capsys, "plan", "--local", "--dir", str(repo))
    assert rc == 0, out
    assert "base: origin/main ← feature" in out and "add two files" in out
    assert out.index("1. src/a.py (added, +1/−0)") < out.index("2. AAA.md")
    assert git(repo, "status", "--porcelain") == ""


def test_local_plan_resumes_from_a_path_or_lists_close_ones(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "plan", "--local", "--from", "AAA.md", "--dir", str(repo))
    assert rc == 0 and "start: 2" in out
    rc, out = run(capsys, "plan", "--local", "--from", "src/b.py", "--dir", str(repo))
    assert rc == 1 and "src/a.py" in out


def test_local_plan_stops_when_the_base_was_never_fetched(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    rc, out = run(capsys, "plan", "--local", "--dir", str(repo))
    assert rc == 1 and "origin/main is missing" in out


def test_local_plan_asks_the_remote_when_origin_head_is_unrecorded(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    git(tmp_path, "clone", "-q", "--bare", "--branch", "main", str(repo), "origin.git")
    git(repo, "remote", "set-url", "origin", str(tmp_path / "origin.git"))
    git(repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    monkeypatch.setattr(github, "default_branch", lambda *args, **kwargs: "")
    rc, out = run(capsys, "plan", "--local", "--dir", str(repo))
    assert rc == 0, out
    assert "base: origin/main" in out


def test_local_plan_pins_its_base_for_the_diff_steps(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, out = run(capsys, "plan", "--local", "--dir", str(repo))
    assert rc == 0 and "diff-command: fovea walkthrough diff --local --base origin/main <path>" in out
    git(repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    monkeypatch.setattr(github, "default_branch", lambda *args, **kwargs: pytest.fail("base looked up again"))
    rc, out = run(capsys, "diff", "--local", "--base", "origin/main", "src/a.py", "--dir", str(repo))
    assert rc == 0 and "+x = 1" in out


def test_diff_of_an_unchanged_path_is_an_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "diff", "--local", "src/b.py", "--dir", str(repo))
    assert rc == 1 and "does not change src/b.py" in out


def test_a_closing_ticket_that_times_out_leaves_the_plan_standing(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("gh", 60)

    fake_pr(monkeypatch, [FileChange("a", "modified", 1, 0)])
    monkeypatch.setattr(github_tracker, "fetch", slow)
    rc, out = run(capsys, "plan", "--pr", "8", "--dir", str(repo))
    assert rc == 0 and "unreadable" in out
    monkeypatch.setattr(github_pr, "view", slow)
    rc, out = run(capsys, "plan", "--pr", "8", "--dir", str(repo))
    assert rc == 1 and "timed out" in out


def test_local_diff_runs_from_a_subdirectory(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "diff", "--local", "src/a.py", "--dir", str(repo / "src"))
    assert rc == 0 and "+x = 1" in out


def fake_pr(monkeypatch: pytest.MonkeyPatch, changes: list[FileChange]) -> None:
    pr = github_pr.PrView(8, "Title", "Body", "main", "f", "0" * 40, "1" * 40, "u", ("https://x/issues/5",))
    monkeypatch.setattr(github_pr, "view", lambda repo, number="", **kw: pr)
    monkeypatch.setattr(github_pr, "files", lambda repo, number, **kw: changes)
    monkeypatch.setattr(github_pr, "contents", lambda repo, path, ref, **kw: f"{path}@{ref[0]}")
    monkeypatch.setattr(github_pr, "merge_base", lambda repo, base, head, **kw: "2" * 40, raising=False)
    ticket = TicketFact("github", "5", "u5", "Why", "Because", "open", ())
    monkeypatch.setattr(github_tracker, "fetch", lambda repo, number, **kw: ticket)


def test_pr_plan_carries_the_body_closing_ticket_and_diff_command(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pr(monkeypatch, [FileChange("uv.lock", "modified", 1, 1), FileChange("yarn.lock", "modified", -1, -1)])
    rc, out = run(capsys, "plan", "--pr", "8", "--dir", str(repo))
    assert rc == 0, out
    assert "closing ticket 5: Why" in out and "Because" in out
    assert "diff-command: fovea walkthrough diff --pr 8" in out
    assert "1. mechanical files (2): uv.lock (modified, +1/−1); yarn.lock (modified, binary)" in out


def test_pr_plan_reads_files_from_the_repo_the_pr_lives_in(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pr(monkeypatch, [])
    upstream = "https://github.com/up/r/pull/8"
    pr = github_pr.PrView(8, "Title", "Body", "main", "f", "0" * 40, "1" * 40, upstream)
    asked: list[str] = []

    def files(slug: str, number: int, **kwargs: object) -> list[FileChange]:
        asked.append(slug)
        return [FileChange("a", "modified", 1, 0)]

    monkeypatch.setattr(github_pr, "view", lambda slug, number="", **kwargs: pr)
    monkeypatch.setattr(github_pr, "files", files)
    rc, out = run(capsys, "plan", "--dir", str(repo))
    assert rc == 0, out
    assert asked == ["up/r"] and "--repo up/r" in out


def test_a_branch_without_a_pr_names_the_two_ways_on(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*args: object, **kwargs: object) -> None:
        raise github.ForgeError("no pull requests found")

    monkeypatch.setattr(github_pr, "view", missing)
    rc, out = run(capsys, "plan", "--dir", str(repo))
    assert rc == 1 and "--pr <N>" in out and "--local" in out


def test_pr_diff_uses_the_api_patch_and_falls_back_to_file_contents(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pr(monkeypatch, [
        FileChange("whole", "modified", 1, 0, patch="@@ -0,0 +1 @@\n+hello"),
        FileChange("cut", "modified", 9, 0, patch="@@ -0,0 +1 @@\n+only one"),
    ])
    args = ("diff", "--pr", "8", "--base", "0" * 40, "--head", "1" * 40, "--dir", str(repo))
    rc, out = run(capsys, *args, "whole")
    assert rc == 0 and "+hello" in out
    rc, out = run(capsys, *args, "cut")
    assert "cut@2" in out and "cut@1" in out, "before is read at the merge base, not the base tip"
    rc, out = run(capsys, *args, "other")
    assert rc == 1 and "does not change other" in out


def test_pr_diff_from_the_api_refuses_a_head_that_moved_since_the_plan(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pr(monkeypatch, [FileChange("whole", "modified", 1, 0, patch="@@ -0,0 +1 @@\n+newer")])
    args = ("diff", "--pr", "8", "--base", "0" * 40, "--head", "3" * 40, "--dir", str(repo))
    rc, out = run(capsys, *args, "whole")
    assert rc == 1 and "run the plan again" in out and "newer" not in out


def test_a_pure_rename_is_said_as_such_without_fetching_the_file(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pr(monkeypatch, [FileChange("new.py", "renamed", previous="old.py")])
    rc, out = run(capsys, "plan", "--pr", "8", "--dir", str(repo))
    assert rc == 0 and "new.py (renamed from old.py, no text diff)" in out
    args = ("diff", "--pr", "8", "--base", "0" * 40, "--head", "1" * 40, "--dir", str(repo))
    rc, out = run(capsys, *args, "new.py")
    assert rc == 0 and out.strip() == "renamed from old.py, no content change"


def test_pr_diff_prefers_commits_already_present(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base, head = git(repo, "rev-parse", "origin/main"), git(repo, "rev-parse", "HEAD")
    rc, out = run(capsys, "diff", "--pr", "8", "--base", base, "--head", head, "src/a.py", "--dir", str(repo))
    assert rc == 0 and "+x = 1" in out


def test_ticket_and_document_plans(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pr(monkeypatch, [])
    rc, out = run(capsys, "plan", "--dir", str(repo), "--", "ticket", "5")
    assert rc == 0 and "kind: ticket" in out and "Because" in out
    rc, out = run(capsys, "plan", "--dir", str(repo), "--", "https://github.com/o/r/issues/5")
    assert rc == 0 and "kind: ticket" in out and "Because" in out
    rc, out = run(capsys, "plan", "--dir", str(repo), "--", "AAA.md")
    assert rc == 0 and "kind: path" in out and "value: AAA.md" in out


def test_nav(state_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "nav", "skip", "--at", "1", "--of", "3")
    assert rc == 0 and out.split() == ["action:", "skipped", "index:", "2", "remaining:", "1"]
    rc, out = run(capsys, "nav", "next", "--at", "4", "--of", "3")
    assert rc == 1 and "outside" in out
