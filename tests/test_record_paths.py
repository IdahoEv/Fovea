"""Record path resolution, pure-stdlib git dirs, project registration, and info/exclude (ADR-0003)."""

from __future__ import annotations

import fcntl
import os
import threading
from pathlib import Path

import pytest

from conftest import git
from fovea.lifecycle import workstream
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import locks, paths, query


def test_state_root_honors_xdg_state_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    root = paths.state_root()
    assert root == tmp_path / "s" / "fovea"
    assert paths.session_path("claude-abc") == root / "sessions" / "claude-abc.json"
    assert paths.index_path("ws-0123456789ab") == root / "open" / "ws-0123456789ab.json"
    assert paths.telemetry_host_path() == root / "telemetry" / "host.json"
    assert paths.projects_path() == root / "projects.json"
    assert paths.readings_path("claude-abc") == root / "readings" / "claude-abc.json"
    assert paths.cache_pr_path("acme", "widget", 4) == root / "cache" / "prs" / "acme__widget__4.json"
    assert paths.cache_host_path("h1") == root / "cache" / "hosts" / "h1.json"

    monkeypatch.delenv("XDG_STATE_HOME")
    assert paths.state_root() == Path.home() / ".local" / "state" / "fovea"


def test_state_dir_overrides_xdg_state_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("FOVEA_STATE_DIR", str(tmp_path / "isolated"))
    assert paths.state_root() == tmp_path / "isolated"
    assert paths.state_root({"FOVEA_STATE_DIR": "/explicit", "XDG_STATE_HOME": "/x"}) == Path("/explicit")


def test_blank_state_dir_falls_back_to_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("FOVEA_STATE_DIR", "  ")
    assert paths.state_root() == tmp_path / "xdg" / "fovea"


def test_state_root_rejects_path_like_ids(state_root: Path) -> None:
    with pytest.raises(ValueError):
        paths.session_path("../escape")
    with pytest.raises(ValueError):
        paths.index_path(".hidden")
    with pytest.raises(ValueError):
        paths.readings_path("../escape")
    with pytest.raises(ValueError):
        paths.cache_host_path("a/b")
    with pytest.raises(ValueError):
        paths.cache_pr_path("acme", "..", 4)


def test_git_dirs_resolve_without_git_for_main_and_linked_worktrees(repo: Path, worktree: Path) -> None:
    main_git = paths.git_dir(repo)
    assert main_git == (repo / ".git").resolve()
    assert paths.common_dir(main_git) == main_git
    assert paths.current_branch(main_git) == "main"

    linked = paths.git_dir(worktree)
    assert linked is not None
    assert linked == Path(git(worktree, "rev-parse", "--absolute-git-dir")).resolve()
    assert paths.common_dir(linked) == main_git
    assert paths.current_branch(linked) == "Is7-add-widget"
    assert paths.repo_slug(linked) == "acme/widget"
    (worktree / "src").mkdir()
    assert paths.find_worktree_root(worktree / "src") == worktree.resolve()


def test_workstream_write_excludes_record_and_registers_project(
    state_root: Path, repo: Path, worktree: Path
) -> None:
    env = LifecycleEnv()
    rec = workstream.create(
        worktree,
        slug="add widget",
        tickets=[{"provider": "github", "id": "7"}],
        branch="Is7-add-widget",
        origin="ticket",
        env=env,
    )
    assert rec["id"].startswith("ws-") and len(rec["id"]) == 15
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".workstream.json" in exclude.splitlines()
    assert git(worktree, "status", "--porcelain") == ""

    index = query.read_index(rec["id"])
    assert index is not None and index["path"] == str(worktree.resolve())
    projects = query.read_projects()["projects"]
    assert list(projects) == [str((repo / ".git").resolve())]

    workstream.update(worktree, lambda r: {**r, "title": "Add the widget"}, env=env)
    exclude_lines = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert exclude_lines.count(".workstream.json") == 1


def test_disposable_readings_and_caches_write_atomically(state_root: Path) -> None:
    from fovea.record import store

    store.write_reading("claude-abc", {"cost": 1.5})
    store.write_cache_host("h1", {"sessions": []})
    store.write_cache_pr("acme", "widget", 4, {"checks_passed": True})
    reading = query.read_reading("claude-abc")
    assert reading is not None and reading["cost"] == 1.5 and "read_at" in reading
    assert query.list_readings() == {"claude-abc": reading}
    host = query.read_cache_host("h1")
    assert host is not None and host["sessions"] == []
    pr = query.read_cache_pr("acme", "widget", 4)
    assert pr is not None and pr["checks_passed"] is True


def test_state_dir_expands_a_home_prefix() -> None:
    assert paths.state_root({"FOVEA_STATE_DIR": "~/x"}) == (Path.home() / "x").resolve()


def test_state_root_resolves_relative_and_symlinked_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FOVEA_STATE_DIR", "rel-state")
    assert paths.state_root() == (tmp_path / "rel-state").resolve()
    real = tmp_path / "real-state"
    real.mkdir()
    link = tmp_path / "link-state"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("FOVEA_STATE_DIR", str(link))
    assert paths.state_root() == real.resolve()


def test_runtime_files_live_under_state_root_not_git_dir(state_root: Path, worktree: Path) -> None:
    env = LifecycleEnv()
    workstream.create(
        worktree, slug="add widget", tickets=[], branch="Is7-add-widget", origin="ticket", env=env
    )
    for helper in (
        paths.last_good_path, paths.pending_launch_path, paths.review_report_path,
        paths.pr_draft_path, paths.sync_state_path,
    ):
        located = helper(worktree)
        assert located.parent == paths.worktree_state_dir(worktree)
        assert state_root.resolve() in located.parents or str(located).startswith(str(state_root))
    assert paths.last_good_path(worktree).is_file()

    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    assert not (gitdir / "fovea-workstream.json").exists()
    assert not (gitdir / "fovea-pending-launch.json").exists()
    assert not paths.legacy_sync_state_path(gitdir).exists()
    assert not (gitdir / "fovea-record.lock").exists()
    assert not list(gitdir.glob("fovea-*.lock"))
    assert (paths.state_root() / "locks" / "worktrees").is_dir()


def test_record_lock_waits_on_existing_legacy_git_dir_lock(state_root: Path, worktree: Path) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    legacy = gitdir / paths.RECORD_LOCK_FILENAME
    legacy.touch()
    fd = os.open(legacy, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    acquired = threading.Event()

    def contend() -> None:
        with locks.with_record_lock(worktree):
            acquired.set()

    thread = threading.Thread(target=contend, daemon=True)
    try:
        thread.start()
        assert not acquired.wait(0.2)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    thread.join(timeout=2)
    assert acquired.is_set()


def test_last_good_falls_back_to_legacy_git_dir_copy(worktree: Path) -> None:
    import json

    from fovea.record import write as record_write

    env = LifecycleEnv()
    rec = workstream.create(
        worktree, slug="add widget", tickets=[], branch="Is7-add-widget", origin="ticket", env=env
    )
    # Simulate a pre-relocation install: copy lives only in <git-dir>.
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    legacy = paths.legacy_last_good_path(gitdir)
    legacy.write_text(paths.last_good_path(worktree).read_text(encoding="utf-8"), encoding="utf-8")
    paths.last_good_path(worktree).unlink()
    assert query.read_last_good(worktree, "Is7-add-widget") is not None
    # A clobbered legacy rewrite still recovers over the legacy copy.
    on_disk = json.loads((worktree / ".workstream.json").read_text(encoding="utf-8"))
    on_disk.pop("id", None)
    on_disk.pop("title", None)
    (worktree / ".workstream.json").write_text(json.dumps(on_disk), encoding="utf-8")
    read = record_write.read_last_good(worktree, "Is7-add-widget")
    assert read is not None and read["id"] == rec["id"]


def test_successful_write_retires_legacy_git_dir_copy(state_root: Path, worktree: Path) -> None:
    env = LifecycleEnv()
    workstream.create(
        worktree, slug="add widget", tickets=[], branch="Is7-add-widget", origin="ticket", env=env
    )
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    legacy = paths.legacy_last_good_path(gitdir)
    legacy.write_text("{}", encoding="utf-8")
    workstream.update(worktree, lambda r: {**r, "title": "New title"}, env=env)
    assert not legacy.exists()


def test_destroy_survives_read_only_git_dir(state_root: Path, worktree: Path) -> None:
    from fovea.record import write as record_write

    env = LifecycleEnv()
    workstream.create(
        worktree, slug="add widget", tickets=[], branch="Is7-add-widget", origin="ticket", env=env
    )
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    paths.legacy_last_good_path(gitdir).write_text("{}", encoding="utf-8")
    gitdir.chmod(0o555)
    try:
        destroyed = record_write.destroy_workstream(worktree, before_delete=None)
    finally:
        gitdir.chmod(0o755)
    assert destroyed is not None
    assert not (worktree / ".workstream.json").exists()
