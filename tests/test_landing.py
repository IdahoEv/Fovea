"""The merge-proof verdict ladder, the git probes under it, and the calling session's scheduled shutdown."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import git, make_repo
from fovea.adapters.agent import claude
from fovea.adapters.worktree import landing as probes
from fovea.contracts import PrFacts
from fovea.lifecycle import landing as landing_lc

MERGED = PrFacts(number=9, state="merged", head="h", merge_commit="m", base="main")
READY = landing_lc.Facts(
    branch="b", head="t", pr=MERGED, base="main", base_fetch="ok", merged="yes", head_matches="same"
)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, "ready"),
        ({"head": ""}, "unknown"),
        ({"pr": None}, "no-pr"),
        ({"pr": None, "pr_lookup_failed": True}, "unknown"),
        ({"merged": "unknown"}, "unknown"),
        ({"pr": replace(MERGED, state="open")}, "not-merged"),
        ({"pr_open_other": (12,)}, "not-merged"),
        ({"head_matches": "behind"}, "ready"),
        ({"head_matches": "unknown"}, "unknown"),
        ({"head_matches": "ahead", "local_commits_in_base": "no"}, "local-commits"),
        ({"head_matches": "diverged", "local_commits_in_base": "yes"}, "ready"),
        ({"head_matches": "ahead", "local_commits_in_base": "yes", "base_fetch": "failed"}, "local-commits"),
        ({"head_matches": "ahead", "local_commits_in_base": "yes", "shallow": True}, "local-commits"),
        ({"merged": "no", "merge_commit_landed": "yes"}, "ready"),
        ({"base_fetch": "failed"}, "unknown"),
        ({"merged": "no", "merge_commit_landed": "yes", "base_fetch": "failed"}, "unknown"),
        ({"merged": "no", "merge_commit_landed": "no"}, "not-on-base"),
        ({"merged": "no", "merge_commit_landed": "no", "base_fetch": "failed"}, "squash-merged"),
        ({"merged": "no", "merge_commit_landed": "no", "base_source": "default_pr_base_gone"}, "squash-merged"),
        ({"merged": "no", "merge_commit_landed": "unknown"}, "squash-merged"),
    ],
)
def test_verdict(changes: dict[str, object], expected: str) -> None:
    assert landing_lc.verdict(replace(READY, **changes)) == expected


def test_a_merged_pr_outranks_a_newer_one_that_is_not() -> None:
    newer = PrFacts(number=20, state="closed")
    assert landing_lc.choose_pr([MERGED, newer]) == MERGED
    assert landing_lc.open_other([MERGED, PrFacts(number=21, state="open")], MERGED) == (21,)


@pytest.mark.parametrize(
    ("body", "claimed"),
    [("Closes #7", True), ("fixes #7.", True), ("Resolved #7", True), ("Refs #7", False), ("Closes #70", False)],
)
def test_claims_ticket(body: str, claimed: bool) -> None:
    assert landing_lc.claims_ticket(body, "7") is claimed


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A work clone whose origin/main exists, with a feature branch one commit past it."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    work = make_repo(tmp_path / "work")
    git(work, "remote", "set-url", "origin", str(origin))
    git(work, "push", "-q", "origin", "main")
    git(work, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
    git(work, "checkout", "-q", "-b", "feat")
    (work / "f.txt").write_text("1\n", encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "feature")
    return work


def test_branch_in_base_follows_origin_main(clone: Path) -> None:
    assert probes.branch_in_base(clone, "feat", "main") == "no"
    git(clone, "push", "-q", "origin", "feat:main")
    git(clone, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
    assert probes.branch_in_base(clone, "feat", "main") == "yes"
    assert probes.branch_in_base(clone, "feat", "gone") == "unknown"


def test_head_relation_is_by_ancestry(clone: Path) -> None:
    head = git(clone, "rev-parse", "HEAD")
    parent = git(clone, "rev-parse", "HEAD~1")
    assert probes.head_relation(clone, head, head) == "same"
    assert probes.head_relation(clone, head, parent) == "ahead"
    assert probes.head_relation(clone, parent, head) == "behind"
    assert probes.head_relation(clone, head, "") == "unknown"


def test_local_commits_beyond_the_pr_count_as_landed_when_patch_equivalent_on_base(clone: Path) -> None:
    pr_head = git(clone, "rev-parse", "HEAD")
    (clone / "g.txt").write_text("2\n", encoding="utf-8")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", "extra")
    extra = git(clone, "rev-parse", "HEAD")
    assert probes.local_commits_in_base(clone, extra, "ahead", "main", pr_head) == "no"

    git(clone, "checkout", "-q", "-b", "base-copy", "origin/main")
    git(clone, "cherry-pick", pr_head, extra)
    git(clone, "push", "-q", "origin", "base-copy:main")
    git(clone, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")

    assert probes.local_commits_in_base(clone, extra, "ahead", "main", pr_head) == "yes"
    assert probes.local_commits_in_base(clone, extra, "same", "main", pr_head) == ""


def test_delete_branch_at_refuses_a_branch_that_moved_since_the_proof(clone: Path) -> None:
    proven = git(clone, "rev-parse", "HEAD")
    (clone / "late.txt").write_text("x\n", encoding="utf-8")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", "late")
    git(clone, "checkout", "-q", "main")

    assert probes.delete_branch_at(clone, "feat", proven) != ""
    assert git(clone, "branch", "--list", "feat") != ""
    assert probes.delete_branch_at(clone, "feat", git(clone, "rev-parse", "feat")) == ""
    assert git(clone, "branch", "--list", "feat") == ""


def test_locked_paths_lists_locked_worktrees(clone: Path, tmp_path: Path) -> None:
    git(clone, "checkout", "-q", "main")
    other = tmp_path / "other"
    git(clone, "worktree", "add", "-q", str(other), "feat")
    git(clone, "worktree", "lock", str(other))
    assert probes.locked_paths(clone) == {str(other.resolve())} or probes.locked_paths(clone) == {str(other)}


def test_shutdown_removes_the_session_by_job_id_not_the_launch_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = tmp_path / "claude-config" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "123.json").write_text(
        json.dumps({"pid": 123, "sessionId": "native-77", "jobId": "job-abc"}), encoding="utf-8"
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    spawned: list[list[str]] = []

    result = claude.schedule_shutdown("native-77", spawn=lambda argv, **_: spawned.append(argv))

    assert result.stopped
    [argv] = spawned
    assert argv[-1] == "job-abc" and "claude rm" in argv[2]


def test_shutdown_starts_the_follow_up_from_the_given_directory(tmp_path: Path) -> None:
    spawned: list[dict[str, object]] = []
    claude.schedule_shutdown("native-1", spawn=lambda argv, **kw: spawned.append(kw), then=["true"], cwd=tmp_path)

    assert spawned[0]["cwd"] == tmp_path


def test_shutdown_falls_back_to_the_native_id_and_reports_a_spawn_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    spawned: list[list[str]] = []
    assert claude.schedule_shutdown("native-9", spawn=lambda argv, **_: spawned.append(argv)).stopped
    assert spawned[0][-1] == "native-9"

    def fail(argv: list[str], **_: object) -> None:
        raise OSError("no sh")

    assert claude.schedule_shutdown("native-9", spawn=fail).detail.startswith("spawn_failed")
    assert claude.schedule_shutdown("").detail == "no_native_id"
