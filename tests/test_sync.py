"""Tests for `fovea sync`. Fixtures are throwaway repos with a bare local origin, driven through
the real CLI with a stub `gh` and no dotfiles helpers on PATH."""

from __future__ import annotations

import atexit
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import SYSTEM_PATH, git, make_repo
from fovea.commands.sync import handle as sync_handle
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths

SRC = Path(__file__).resolve().parents[1] / "src"
ENV = LifecycleEnv()

GH_STUB = '''#!{py}
import os, sys
args = sys.argv[1:]
if args[:2] == ["pr", "list"]:
    path = os.environ.get("GH_PR_LIST_JSON", "")
    if path and os.path.exists(path):
        print(open(path).read())
        sys.exit(0)
sys.exit(1)
'''


@functools.cache
def _origin_template() -> tuple[Path, Path]:
    """A bare origin and the clone tracking it, built once and copied per test."""
    root = Path(tempfile.mkdtemp(prefix="fovea-test-sync-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    origin = root / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo = make_repo(root / "repo")
    git(repo, "remote", "set-url", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    git(repo, "remote", "set-head", "origin", "main")
    return origin, repo


@pytest.fixture
def sync_world(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> SimpleNamespace:
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir()
    monkeypatch.setenv("FOVEA_SYNC_TEST_BIN", str(bin_dir))
    gh = bin_dir / "gh"
    gh.write_text(GH_STUB.replace("{py}", sys.executable), encoding="utf-8")
    gh.chmod(0o755)
    origin = tmp_path / "remote" / "widget.git"
    repo = tmp_path / "projects" / "widget"
    template_origin, template_repo = _origin_template()
    shutil.copytree(template_origin, origin)
    shutil.copytree(template_repo, repo)
    config = repo / ".git" / "config"
    config.write_text(config.read_text(encoding="utf-8").replace(str(template_origin), str(origin)), encoding="utf-8")
    return SimpleNamespace(repo=repo, origin=origin, tmp=tmp_path, bin=bin_dir)


def sync(wt: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    stub_bin = os.environ.get("FOVEA_SYNC_TEST_BIN", "/nonexistent")
    env = {
        **os.environ,
        "PATH": os.pathsep.join([stub_bin, SYSTEM_PATH]),
        "PYTHONPATH": str(SRC) + os.pathsep + os.environ.get("PYTHONPATH", ""),
    }
    result = subprocess.run(
        [sys.executable, "-m", "fovea.cli", "sync", "--dir", str(wt), *args],
        cwd=wt, env=env, capture_output=True, text=True, timeout=120,
    )
    kv = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    return result, kv


def commit_file(cwd: Path, name: str, content: str, message: str | None = None) -> None:
    (cwd / name).write_text(content, encoding="utf-8")
    git(cwd, "add", "-A")
    git(cwd, "commit", "-qm", message or name)


def advance_main(world: SimpleNamespace, name: str = "upstream", content: str | None = None) -> None:
    commit_file(world.repo, f"{name}.txt", content or name)
    git(world.repo, "push", "-q", "origin", "main")


def remote_head(world: SimpleNamespace, branch: str) -> str:
    return git(world.origin, "rev-parse", f"refs/heads/{branch}")


def parents(wt: Path) -> list[str]:
    return git(wt, "rev-list", "--parents", "-n1", "HEAD").split()[1:]


def worktree(world: SimpleNamespace, branch: str = "feat", *, pushed: bool = True) -> Path:
    wt = world.tmp / f"wt-{branch}"
    git(world.repo, "worktree", "add", "-q", "-b", branch, str(wt))
    commit_file(wt, f"{branch}.txt", f"{branch} work\n")
    if pushed:
        git(wt, "push", "-q", "-u", "origin", branch)
    return wt


def conflicting_branch(world: SimpleNamespace) -> Path:
    wt = worktree(world, pushed=False)
    commit_file(wt, "shared.txt", "branch side\n", "branch shared")
    git(wt, "push", "-q", "-u", "origin", "feat")
    advance_main(world, "shared", "main side\n")
    return wt


def diverge_remote(world: SimpleNamespace, branch: str = "feat") -> None:
    other = world.tmp / "other-clone"
    git(world.tmp, "clone", "-q", str(world.origin), str(other))
    git(other, "config", "user.email", "t@example.com")
    git(other, "config", "user.name", "T")
    git(other, "checkout", "-q", branch)
    commit_file(other, "elsewhere.txt", "elsewhere\n")
    git(other, "push", "-q", "origin", branch)


def set_sync_method(value: str) -> None:
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"git:\n  sync_method: {value}\n", encoding="utf-8")


def sync_state_path(wt: Path) -> Path:
    return paths.sync_state_path(wt)


def stub_pr_list(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    path = world.tmp / "pr-list.json"
    path.write_text(body, encoding="utf-8")
    monkeypatch.setenv("GH_PR_LIST_JSON", str(path))


def open_pr_body(**overrides: object) -> str:
    pr = {"number": 7, "state": "OPEN", "baseRefName": "release",
          "url": "https://example.invalid/pr/7", "title": "t", "headRefOid": "", "mergedAt": None}
    pr.update(overrides)
    return json.dumps([pr])


def test_up_to_date_prints_one_line_and_pushes_nothing(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    before = remote_head(sync_world, "feat")
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(result.stdout.strip().splitlines()) == 1
    assert "up to date" in result.stdout
    assert remote_head(sync_world, "feat") == before


def test_clean_merge_is_committed_and_pushed(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 2
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert len(result.stdout.strip().splitlines()) == 1
    assert (wt / "upstream.txt").exists()


def test_branch_without_upstream_is_pushed_with_tracking(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world, pushed=False)
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert git(wt, "rev-parse", "--abbrev-ref", "@{u}") == "origin/feat"


def test_push_records_the_pr_head(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    workstream_lc.create(wt, slug="sync", tickets=[], branch="feat", origin="ticket", env=ENV)
    pr_lc.record_pr(wt, number=7, state="open", head="0" * 40, env=ENV)
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    record = json.loads((wt / ".workstream.json").read_text(encoding="utf-8"))
    assert record["prs"][0]["head"] == git(wt, "rev-parse", "HEAD")
    assert record["prs"][0]["head_source"] == "push"


def test_push_without_a_record_writes_no_record(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (wt / ".workstream.json").exists()


def test_conflict_hands_back_with_files_and_pushes_nothing(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    before = remote_head(sync_world, "feat")
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "conflict"
    assert out["files"] == "shared.txt"
    assert out["base"] == "origin/main"
    assert out["next"] == "fovea sync --finish"
    assert git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    assert remote_head(sync_world, "feat") == before


def test_sync_state_lives_under_state_root_not_git_dir(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "conflict"
    state_path = sync_state_path(wt)
    assert state_path.is_file()
    assert state_path == paths.worktree_state_dir(wt) / paths.SYNC_STATE_FILENAME
    gitdir = Path(git(wt, "rev-parse", "--absolute-git-dir"))
    assert not (gitdir / paths.SYNC_STATE_FILENAME).exists()


def test_sync_state_reads_and_retires_legacy_git_dir_copy(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "conflict"
    state_path = sync_state_path(wt)
    legacy = Path(git(wt, "rev-parse", "--absolute-git-dir")) / paths.SYNC_STATE_FILENAME
    legacy.write_text(state_path.read_text(encoding="utf-8"), encoding="utf-8")
    state_path.unlink()
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not state_path.exists()
    assert not legacy.exists()


def test_finish_commits_the_resolution_and_pushes(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    sync(wt)
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 2
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_finish_with_unresolved_paths_hands_back_and_pushes_nothing(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    before = remote_head(sync_world, "feat")
    sync(wt)
    result, out = sync(wt, "--finish")
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "unresolved"
    assert "shared.txt" in out["files"]
    assert remote_head(sync_world, "feat") == before


def test_finish_without_an_operation_in_progress_is_refused(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    commit_file(wt, "local.txt", "x")
    before = remote_head(sync_world, "feat")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 1, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == before


def test_finish_with_unrelated_dirty_files_is_refused(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    before = remote_head(sync_world, "feat")
    sync(wt)
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    (wt / "README.md").write_text("stray edit\n", encoding="utf-8")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 1, result.stdout + result.stderr
    assert git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    assert remote_head(sync_world, "feat") == before


def test_finish_retries_a_push_that_failed_after_a_clean_merge(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    diverge_remote(sync_world)
    advance_main(sync_world)
    result, out = sync(wt)
    assert result.returncode == 3
    assert out["handoff"] == "push-failed", result.stdout + result.stderr
    assert out["next"] == "git pull --no-rebase origin feat && fovea sync --method merge"
    git(wt, "pull", "-q", "--no-rebase", "--no-edit", "origin", "feat")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_finish_pushes_a_branch_that_has_no_remote_ref_yet(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world, pushed=False)
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_push_targets_the_feature_branch_not_a_foreign_upstream(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    git(wt, "branch", "--set-upstream-to=origin/main")
    advance_main(sync_world)
    before = remote_head(sync_world, "main")
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert remote_head(sync_world, "main") == before


def test_rerun_during_merge_in_progress_is_refused(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    sync(wt)
    result, _ = sync(wt)
    assert result.returncode == 1


def test_dirty_tree_is_refused(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    advance_main(sync_world)
    (wt / "scratch.txt").write_text("wip", encoding="utf-8")
    result, _ = sync(wt)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "uncommitted" in result.stderr
    assert "upstream.txt" not in os.listdir(wt)


def corrupt_index(wt: Path) -> None:
    Path(git(wt, "rev-parse", "--absolute-git-dir"), "index").write_bytes(b"not an index")


def test_unreadable_status_refuses_a_sync_before_fetching(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    advance_main(sync_world)
    corrupt_index(wt)
    result, _ = sync(wt)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "git status" in result.stderr
    assert "upstream.txt" not in os.listdir(wt)


def test_unreadable_status_refuses_finish_before_pushing(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world, pushed=False)
    corrupt_index(wt)
    result, _ = sync(wt, "--finish")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "git status" in result.stderr
    assert git(sync_world.repo, "ls-remote", "origin", "refs/heads/feat") == ""


def test_unreadable_status_during_a_paused_finish_names_git_status(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    before = remote_head(sync_world, "feat")
    sync(wt)
    corrupt_index(wt)
    result, _ = sync(wt, "--finish")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "git status" in result.stderr
    assert remote_head(sync_world, "feat") == before


def test_detached_head_is_refused(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    git(wt, "checkout", "-q", "--detach")
    result, _ = sync(wt)
    assert result.returncode == 1
    assert "detached" in result.stderr


def test_base_branch_is_refused(sync_world: SimpleNamespace) -> None:
    advance_main(sync_world)
    result, _ = sync(sync_world.repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "base branch" in result.stderr


def test_open_pr_base_other_than_default_is_the_sync_base(
    sync_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_pr_list(sync_world, monkeypatch, open_pr_body())
    git(sync_world.repo, "checkout", "-q", "-b", "release")
    advance_main(sync_world, "rel-only")
    git(sync_world.repo, "push", "-q", "origin", "release")
    git(sync_world.repo, "checkout", "-q", "main")
    git(sync_world.repo, "reset", "-q", "--hard", "origin/main")
    wt = worktree(sync_world)
    advance_main(sync_world, "main-only")
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "origin/release" in result.stdout
    assert (wt / "rel-only.txt").exists()
    assert not (wt / "main-only.txt").exists()


def test_rebase_finish_keeps_the_pr_base(
    sync_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_pr_list(sync_world, monkeypatch, open_pr_body())
    wt = conflicting_branch(sync_world)
    git(sync_world.repo, "push", "-q", "origin", "main:release")
    set_sync_method("rebase")
    result, out = sync(wt)
    assert result.returncode == 3
    assert out["base"] == "origin/release", result.stdout + result.stderr
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "origin/release" in result.stdout


@pytest.mark.parametrize("body", [open_pr_body(state="MERGED"), "{not json", "null"])
def test_non_open_or_failed_pr_lookup_falls_back_to_the_default_base(
    sync_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    stub_pr_list(sync_world, monkeypatch, body)
    git(sync_world.repo, "push", "-q", "origin", "main:release")
    wt = worktree(sync_world)
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "origin/main" in result.stdout


def test_rejected_push_hands_back(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    diverge_remote(sync_world)
    advance_main(sync_world)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    assert "rejected" in out["detail"]
    assert out["files"] == "elsewhere.txt"
    assert out["next"] == "git pull --no-rebase origin feat && fovea sync --method merge"


def test_rebase_method_rewrites_and_force_pushes_with_lease(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    set_sync_method("rebase")
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 1
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert "rebase" in result.stdout


def test_method_flag_overrides_config_default(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    advance_main(sync_world)
    result, _ = sync(wt, "--method", "rebase")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 1
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert "rebase" in result.stdout


def test_method_flag_merge_overrides_rebase_config(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    set_sync_method("rebase")
    advance_main(sync_world)
    result, _ = sync(wt, "--method", "merge")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 2
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert "merge" in result.stdout


def test_reconcile_command_carries_the_method_override(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    diverge_remote(sync_world)
    advance_main(sync_world)
    result, out = sync(wt, "--method", "rebase")
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    assert out["next"] == "git pull --rebase origin feat && fovea sync --method rebase"


def test_rebase_conflict_hands_back_then_finishes(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    set_sync_method("rebase")
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "conflict"
    assert out["method"] == "rebase"
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 1
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_rebase_does_not_overwrite_commits_pushed_to_the_branch_elsewhere(
    sync_world: SimpleNamespace,
) -> None:
    wt = worktree(sync_world)
    set_sync_method("rebase")
    diverge_remote(sync_world)
    before = remote_head(sync_world, "feat")
    advance_main(sync_world)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    assert out["files"] == "elsewhere.txt"
    assert out["next"] == "git pull --rebase origin feat && fovea sync --method rebase"
    assert remote_head(sync_world, "feat") == before


def test_rebase_guard_sees_a_push_since_the_last_fetch(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    set_sync_method("rebase")
    advance_main(sync_world)
    diverge_remote(sync_world)
    before_head = git(wt, "rev-parse", "HEAD")
    before_remote = remote_head(sync_world, "feat")
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    assert git(wt, "rev-parse", "HEAD") == before_head
    assert remote_head(sync_world, "feat") == before_remote


def test_rebase_rewrites_a_pushed_branch_whose_commit_was_amended(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    set_sync_method("rebase")
    git(wt, "commit", "-q", "--amend", "-m", "feat work amended")
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 1
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_rebase_pushes_an_unpublished_branch(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world, pushed=False)
    set_sync_method("rebase")
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_rebase_ignores_a_stale_tracking_ref_when_the_remote_branch_is_gone(
    sync_world: SimpleNamespace,
) -> None:
    wt = worktree(sync_world)
    set_sync_method("rebase")
    git(sync_world.origin, "update-ref", "-d", "refs/heads/feat")
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_rebase_stops_when_the_branch_fetch_fails(
    sync_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = worktree(sync_world)
    set_sync_method("rebase")
    advance_main(sync_world)
    before = git(wt, "rev-parse", "HEAD")
    monkeypatch.setattr(
        "fovea.adapters.worktree.git.fetch_branch", lambda *a, **k: "error",
    )
    args = SimpleNamespace(dir=str(wt), finish=False, session="", tool="")
    assert sync_handle(args) == 1
    assert git(wt, "rev-parse", "HEAD") == before


def test_finish_recreates_the_branch_when_the_remote_deleted_it(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    set_sync_method("rebase")
    sync(wt)
    git(sync_world.origin, "update-ref", "-d", "refs/heads/feat")
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_rebase_finish_reports_files_when_the_next_commit_conflicts(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world, pushed=False)
    set_sync_method("rebase")
    for name in ("a", "b"):
        commit_file(wt, f"{name}.txt", f"branch {name}\n")
    git(wt, "push", "-q", "-u", "origin", "feat")
    advance_main(sync_world, "a", "main a\n")
    advance_main(sync_world, "b", "main b\n")
    result, out = sync(wt)
    assert result.returncode == 3
    assert out["files"] == "a.txt", result.stdout + result.stderr
    (wt / "a.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "a.txt")
    result, out = sync(wt, "--finish")
    assert result.returncode == 3
    assert out["files"] == "b.txt", result.stdout + result.stderr
    (wt / "b.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "b.txt")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_invalid_sync_method_is_a_usage_error(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    set_sync_method("yolo")
    result, _ = sync(wt)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "git.sync_method" in result.stderr


def test_finish_uses_the_operation_in_progress_not_the_configured_method(
    sync_world: SimpleNamespace,
) -> None:
    wt = conflicting_branch(sync_world)
    sync(wt)
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    set_sync_method("rebase")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 2
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_non_main_default_without_origin_head_is_the_sync_base(
    sync_world: SimpleNamespace,
) -> None:
    wt = worktree(sync_world)
    git(sync_world.repo, "checkout", "-q", "-b", "develop")
    commit_file(sync_world.repo, "dev-only.txt", "dev\n")
    git(sync_world.repo, "push", "-q", "origin", "develop")
    git(sync_world.origin, "symbolic-ref", "HEAD", "refs/heads/develop")
    git(sync_world.repo, "checkout", "-q", "main")
    advance_main(sync_world, "main-only")
    git(wt, "remote", "set-head", "origin", "--delete")
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "origin/develop" in result.stdout
    assert (wt / "dev-only.txt").exists()
    assert not (wt / "main-only.txt").exists()


def test_push_records_only_the_current_pr_head(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    workstream_lc.create(wt, slug="sync", tickets=[], branch="feat", origin="ticket", env=ENV)
    pr_lc.record_pr(wt, number=3, state="merged", head="1" * 40, env=ENV)
    pr_lc.record_pr(wt, number=7, state="open", head="0" * 40, env=ENV)
    advance_main(sync_world)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    record = json.loads((wt / ".workstream.json").read_text(encoding="utf-8"))
    by_number = {p["number"]: p for p in record["prs"]}
    assert by_number[3]["head"] == "1" * 40
    assert by_number[7]["head"] == git(wt, "rev-parse", "HEAD")
    assert by_number[7]["head_source"] == "push"


def test_missing_dir_is_a_usage_error(tmp_path: Path) -> None:
    args = SimpleNamespace(dir=str(tmp_path / "nonexistent"), finish=False)
    assert sync_handle(args) == 1


def test_finish_after_a_rebase_uses_the_rebase_method_when_config_says_merge(
    sync_world: SimpleNamespace,
) -> None:
    wt = conflicting_branch(sync_world)
    set_sync_method("rebase")
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["method"] == "rebase"
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    set_sync_method("merge")
    before = remote_head(sync_world, "feat")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 1
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert remote_head(sync_world, "feat") != before


def test_unresolved_handoff_reports_the_operation_in_progress(
    sync_world: SimpleNamespace,
) -> None:
    wt = conflicting_branch(sync_world)
    sync(wt)
    set_sync_method("rebase")
    result, out = sync(wt, "--finish")
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "unresolved"
    assert out["method"] == "merge"


def test_null_sync_method_is_a_usage_error(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    set_sync_method("null")
    result, _ = sync(wt)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "git.sync_method" in result.stderr


def test_sync_pushes_an_unpublished_branch_when_the_base_is_current(
    sync_world: SimpleNamespace,
) -> None:
    wt = worktree(sync_world, pushed=False)
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert "pushed" in result.stdout
    assert "up to date" not in result.stdout


def test_sync_pushes_local_commits_when_the_base_is_current(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world)
    commit_file(wt, "local.txt", "local\n")
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert "pushed" in result.stdout


@pytest.mark.parametrize("method", ["merge", "rebase"])
def test_sync_hands_off_remote_only_commits_when_the_base_is_current(
    sync_world: SimpleNamespace, method: str
) -> None:
    wt = worktree(sync_world)
    set_sync_method(method)
    diverge_remote(sync_world)
    before_head = git(wt, "rev-parse", "HEAD")
    before_remote = remote_head(sync_world, "feat")
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    assert out["files"] == "elsewhere.txt"
    expected_pull = "git pull --rebase" if method == "rebase" else "git pull --no-rebase"
    assert out["next"] == f"{expected_pull} origin feat && fovea sync --method {method}"
    assert git(wt, "rev-parse", "HEAD") == before_head
    assert remote_head(sync_world, "feat") == before_remote


@pytest.mark.parametrize("method", ["merge", "rebase"])
def test_finish_refuses_an_unrelated_staged_file(sync_world: SimpleNamespace, method: str) -> None:
    wt = conflicting_branch(sync_world)
    set_sync_method(method)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "conflict"
    before_head = git(wt, "rev-parse", "HEAD")
    before_remote = remote_head(sync_world, "feat")
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    (wt / "stray.txt").write_text("stray\n", encoding="utf-8")
    git(wt, "add", "stray.txt")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 1, result.stdout + result.stderr
    assert git(wt, "rev-parse", "HEAD") == before_head
    assert remote_head(sync_world, "feat") == before_remote
    git(wt, "rm", "-qf", "stray.txt")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


@pytest.mark.parametrize("method", ["merge", "rebase"])
def test_finish_allows_clean_changes_staged_by_the_base(
    sync_world: SimpleNamespace, method: str
) -> None:
    wt = conflicting_branch(sync_world)
    advance_main(sync_world, "auto", "auto\n")
    set_sync_method(method)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "conflict"
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")
    assert (wt / "auto.txt").exists()


def test_finish_respects_the_pre_rebase_lease_when_the_remote_moved(
    sync_world: SimpleNamespace,
) -> None:
    wt = conflicting_branch(sync_world)
    set_sync_method("rebase")
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "conflict"
    diverge_remote(sync_world)
    foreign = remote_head(sync_world, "feat")
    git(wt, "fetch", "-q", "origin", "feat")
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    result, out = sync(wt, "--finish")
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    assert "stale info" in out["detail"]
    assert remote_head(sync_world, "feat") == foreign


def test_finish_retries_a_pending_push_after_remote_integrated_the_base(
    sync_world: SimpleNamespace,
) -> None:
    wt = worktree(sync_world)
    diverge_remote(sync_world)
    advance_main(sync_world)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    other = sync_world.tmp / "other-clone"
    git(other, "fetch", "-q", "origin")
    git(other, "merge", "-q", "--no-edit", "origin/main")
    git(other, "push", "-q", "origin", "feat")
    git(wt, "fetch", "-q", "origin", "feat")
    remote_now = remote_head(sync_world, "feat")
    result, out = sync(wt, "--finish")
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    assert remote_head(sync_world, "feat") == remote_now


def test_fresh_remote_default_beats_a_stale_local_origin_head(
    sync_world: SimpleNamespace,
) -> None:
    wt = worktree(sync_world)
    git(sync_world.repo, "checkout", "-q", "-b", "develop")
    commit_file(sync_world.repo, "dev-only.txt", "dev\n")
    git(sync_world.repo, "push", "-q", "origin", "develop")
    git(sync_world.origin, "symbolic-ref", "HEAD", "refs/heads/develop")
    git(sync_world.repo, "checkout", "-q", "main")
    assert git(sync_world.repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD") == "origin/main"
    result, _ = sync(wt)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "origin/develop" in result.stdout
    assert (wt / "dev-only.txt").exists()


def test_finish_retries_failed_push_with_the_recorded_merge_method(
    sync_world: SimpleNamespace,
) -> None:
    wt = worktree(sync_world)
    diverge_remote(sync_world)
    advance_main(sync_world)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    foreign = remote_head(sync_world, "feat")
    set_sync_method("rebase")
    result, out = sync(wt, "--finish")
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    assert out["method"] == "merge"
    assert remote_head(sync_world, "feat") == foreign


def test_finish_retries_failed_push_with_the_recorded_rebase_method(
    sync_world: SimpleNamespace,
) -> None:
    wt = worktree(sync_world)
    set_sync_method("rebase")
    advance_main(sync_world)
    hook = sync_world.origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    hook.unlink()
    set_sync_method("merge")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(parents(wt)) == 1
    assert remote_head(sync_world, "feat") == git(wt, "rev-parse", "HEAD")


def test_finish_refuses_a_rebase_push_without_a_recorded_lease(
    sync_world: SimpleNamespace,
) -> None:
    wt = worktree(sync_world)
    set_sync_method("rebase")
    advance_main(sync_world)
    hook = sync_world.origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    hook.unlink()
    state_path = sync_state_path(wt)
    data = json.loads(state_path.read_text(encoding="utf-8"))
    data.pop("lease_oid", None)
    state_path.write_text(json.dumps(data), encoding="utf-8")
    before = remote_head(sync_world, "feat")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "lease" in result.stderr
    assert remote_head(sync_world, "feat") == before


def test_reconcile_command_quotes_a_branch_name_with_shell_metacharacters(
    sync_world: SimpleNamespace,
) -> None:
    branch = "feat;echo-pwned"
    wt = worktree(sync_world, branch)
    diverge_remote(sync_world, branch)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "push-failed"
    assert out["next"] == f"git pull --no-rebase origin '{branch}' && fovea sync --method merge"


@pytest.mark.parametrize("corruption", ["missing_state", "missing_allowlist", "malformed_allowlist"])
def test_finish_refuses_conflict_without_a_valid_staged_path_allowlist(
    sync_world: SimpleNamespace, corruption: str
) -> None:
    wt = conflicting_branch(sync_world)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "conflict"
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    state_path = sync_state_path(wt)
    if corruption == "missing_state":
        state_path.unlink()
    else:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if corruption == "missing_allowlist":
            data.pop("allowed_staged", None)
        else:
            data["allowed_staged"] = "shared.txt"
        state_path.write_text(json.dumps(data), encoding="utf-8")
    before = remote_head(sync_world, "feat")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 1, result.stdout + result.stderr
    assert git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    assert remote_head(sync_world, "feat") == before


def test_finish_refuses_a_merge_not_started_by_sync(sync_world: SimpleNamespace) -> None:
    wt = conflicting_branch(sync_world)
    git(wt, "fetch", "-q", "origin", "main")
    merged = subprocess.run(
        ["git", "merge", "origin/main"], cwd=wt, capture_output=True, text=True
    )
    assert merged.returncode != 0
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    before = remote_head(sync_world, "feat")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 1, result.stdout + result.stderr
    assert git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    assert remote_head(sync_world, "feat") == before


@pytest.mark.parametrize(
    ("field", "value"), [("branch", "other"), ("method", "rebase")]
)
def test_finish_refuses_when_recorded_state_does_not_match_the_operation(
    sync_world: SimpleNamespace, field: str, value: str
) -> None:
    wt = conflicting_branch(sync_world)
    result, out = sync(wt)
    assert result.returncode == 3, result.stdout + result.stderr
    assert out["handoff"] == "conflict"
    (wt / "shared.txt").write_text("resolved\n", encoding="utf-8")
    git(wt, "add", "shared.txt")
    state_path = sync_state_path(wt)
    data = json.loads(state_path.read_text(encoding="utf-8"))
    data[field] = value
    state_path.write_text(json.dumps(data), encoding="utf-8")
    before = remote_head(sync_world, "feat")
    result, _ = sync(wt, "--finish")
    assert result.returncode == 1, result.stdout + result.stderr
    assert git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    assert remote_head(sync_world, "feat") == before


def test_pushed_head_on_a_newer_schema_record_is_ignored(sync_world: SimpleNamespace) -> None:
    wt = worktree(sync_world, pushed=False)
    (wt / ".workstream.json").write_text(json.dumps({
        "schema_version": 999, "id": "ws-0123456789ab", "slug": "sync", "tickets": [],
        "branch": "feat", "prs": [{"number": 7, "state": "open"}], "stage": "wip",
        "reviews": [], "attention": [],
    }), encoding="utf-8")
    assert pr_lc.record_pushed_head(wt, "0" * 40, env=ENV) is False
    assert json.loads((wt / ".workstream.json").read_text(encoding="utf-8"))["schema_version"] == 999

