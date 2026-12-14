"""Finishing a merged workstream: an alert names what blocked cleanup, and a clean retry clears it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fovea.lifecycle import attention
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import write as record_write
from fovea.record.write import Record

CAUSE = "finish-failed"


def _context(record: Record, worktree: str | Path) -> dict[str, Any]:
    return workstream_lc.telemetry_context(record, workstream_lc.repo_of(worktree))


def hold(worktree: str | Path, blocker: str, *, env: LifecycleEnv) -> Record | None:
    """Keep the record and raise `finish-failed` naming the blocker. A retry with the same blocker leaves the
    open alert and its age alone; a different blocker replaces it."""
    request = f"Cleanup blocked: {blocker}"
    now = env.now()
    raised: dict[str, Any] = {}
    replaced: list[dict[str, Any]] = []

    def mutate(rec: Record) -> Record | None:
        current = [e for e in attention.open_entries(rec) if e.get("cause") == CAUSE]
        if any(e.get("request") == request for e in current):
            return None
        for entry in current:
            entry["cleared_at"] = now
            replaced.append(entry)
        raised.update(attention.add_entry(rec, cause=CAUSE, request=request, now=now))
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=now)
    if written is not None:
        ctx = _context(written, worktree)
        attention.emit_closed(env, replaced, cleared_by="subject_changed", resolution="unknown", context=ctx)
        attention.emit_opened(env, raised, "workstream", ctx)
    return written


def release(worktree: str | Path, *, env: LifecycleEnv) -> list[dict[str, Any]]:
    """Clear `finish-failed` alerts once cleanup can go ahead."""
    now = env.now()
    cleared: list[dict[str, Any]] = []

    def mutate(rec: Record) -> Record | None:
        for entry in attention.open_entries(rec):
            if entry.get("cause") == CAUSE:
                entry["cleared_at"] = now
                cleared.append(entry)
        return rec if cleared else None

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=now)
    if written is not None:
        attention.emit_closed(env, cleared, cleared_by="command", resolution="unknown",
                              context=_context(written, worktree))
    return cleared
