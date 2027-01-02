"""Park a workstream until the user returns to it. Sessions and their alerts stay; views mute them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fovea.lifecycle import attention
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record import write as record_write
from fovea.record.write import Record

BLOCKER_CAUSE = "blocker-closed"
# Claude runs the prompt hook for these too, though no one typed them.
AGENT_PROMPTS = ("<task-notification>",)


def park(
    worktree: str | Path, *, env: LifecycleEnv, reason: str = "", until: dict[str, str] | None = None
) -> None:
    now = env.now()
    entry: dict[str, Any] = {"since": now}
    if reason:
        entry["reason"] = reason
    if until:
        entry["until"] = until

    def mutate(rec: Record) -> Record:
        rec["park"] = entry
        return rec

    record_write.update_workstream(worktree, mutate, root=env.state_root, now=now)
    # Parking again answers the alert; left open, it would return on unpark.
    _clear_blocker_alert(worktree, env=env, cleared_by="command", resolution="unknown")


def _clear_blocker_alert(worktree: str | Path, *, env: LifecycleEnv, cleared_by: str, resolution: str) -> None:
    others = (c for c in attention.WORKSTREAM_CAUSES if c != BLOCKER_CAUSE)
    attention.clear_workstream(
        worktree, cleared_by=cleared_by, resolution=resolution, env=env,
        keep=(*attention.DERIVED_CAUSES, *others),
    )


def unpark(worktree: str | Path, *, env: LifecycleEnv) -> bool:
    removed: list[object] = []

    def mutate(rec: Record) -> Record | None:
        if "park" not in rec:
            return None
        removed.append(rec.pop("park"))
        return rec

    record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    return bool(removed)


def user_prompted(session: Record, prompt: str, *, env: LifecycleEnv) -> None:
    """A prompt from the user in a linked session ends the park, and answers a closed blocker's alert."""
    ws_id = str(session.get("workstream_id", ""))
    if not ws_id or prompt.lstrip().startswith(AGENT_PROMPTS):
        return
    index = query.read_index(ws_id, env.state_root)
    if index is None or not Path(str(index.get("path", ""))).is_dir():
        return
    read = query.read_workstream(str(index["path"]), root=env.state_root)
    if read is None or read.record.get("id") != ws_id:
        return
    unpark(index["path"], env=env)
    _clear_blocker_alert(index["path"], env=env, cleared_by="reply", resolution="answered")
