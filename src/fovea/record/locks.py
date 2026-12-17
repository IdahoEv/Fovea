"""Per-worktree and per-session record locks."""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fovea.record import paths
from fovea.record.files import file_lock


def worktree_lock_path(worktree: str | Path, root: Path | None = None) -> Path:
    return (root or paths.state_root()) / "locks" / "worktrees" / f"{paths.worktree_digest(worktree)}.lock"


def session_lock_path(session_id: str, root: Path | None = None) -> Path:
    paths.session_path(session_id, root)
    return (root or paths.state_root()) / "locks" / "sessions" / f"{session_id}.lock"


@contextmanager
def _legacy_git_lock(worktree: str | Path) -> Iterator[None]:
    """Join an existing pre-relocation git-dir lock read-only, without creating one."""
    gitdir = paths.git_dir(worktree)
    legacy = gitdir / paths.RECORD_LOCK_FILENAME if gitdir is not None else None
    if legacy is None or legacy.is_symlink() or not legacy.is_file():
        yield
        return
    try:
        fd = os.open(legacy, os.O_RDONLY)
    except OSError:
        yield
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


@contextmanager
def with_record_lock(worktree: str | Path, root: Path | None = None) -> Iterator[Path]:
    """Hold the per-worktree lock guarding `.workstream.json` and the pending-launch file."""
    with file_lock(worktree_lock_path(worktree, root)), _legacy_git_lock(worktree):
        yield Path(worktree)


@contextmanager
def with_session_lock(session_id: str, root: Path | None = None) -> Iterator[str]:
    with file_lock(session_lock_path(session_id, root)):
        yield session_id
