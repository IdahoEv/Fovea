"""Records saved outside the worktree while a drop runs, so a failed drop can be retried."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fovea.lifecycle.context import LifecycleEnv
from fovea.record import files, paths

Saved = dict[str, Any]


def save(
    key: str,
    *,
    index: dict[str, Any] | None,
    record: dict[str, Any] | None,
    record_text: str,
    context: dict[str, Any],
    sessions: list[dict[str, Any]],
    env: LifecycleEnv,
) -> Path:
    """Write the index entry, workstream record (parsed and as found on disk), session records, and
    the facts a retry needs once the worktree is gone (`context`)."""
    path = paths.drop_copy_path(key, env.state_root)
    files.atomic_write_json(
        path,
        {"saved_at": env.now(), "index": index, "record": record, "record_text": record_text,
         "context": context, "sessions": sessions},
        root=env.state_root,
    )
    return path


def load(key: str, env: LifecycleEnv) -> Saved | None:
    path = paths.drop_copy_path(key, env.state_root)
    if not path.is_file():
        return None
    try:
        data = files.read_json(path)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def discard(key: str, env: LifecycleEnv) -> None:
    paths.drop_copy_path(key, env.state_root).unlink(missing_ok=True)
