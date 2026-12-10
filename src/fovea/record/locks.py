"""Per-worktree and per-session record locks."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fovea.record import paths
from fovea.record.files import file_lock


def worktree_lock_path(worktree: str | Path, root: Path | None = None) -> Path:
    gitdir = paths.git_dir(worktree)
    if gitdir is not None:
        return gitdir / paths.RECORD_LOCK_FILENAME
    digest = hashlib.sha256(str(Path(worktree).resolve()).encode()).hexdigest()[:16]
    return (root or paths.state_root()) / "locks" / "worktrees" / f"{digest}.lock"


def session_lock_path(session_id: str, root: Path | None = None) -> Path:
    paths.session_path(session_id, root)
    return (root or paths.state_root()) / "locks" / "sessions" / f"{session_id}.lock"


@contextmanager
def with_record_lock(worktree: str | Path, root: Path | None = None) -> Iterator[Path]:
    """Hold the per-worktree lock guarding `.workstream.json` and the pending-launch file."""
    with file_lock(worktree_lock_path(worktree, root)):
        yield Path(worktree)


@contextmanager
def with_session_lock(session_id: str, root: Path | None = None) -> Iterator[str]:
    with file_lock(session_lock_path(session_id, root)):
        yield session_id
