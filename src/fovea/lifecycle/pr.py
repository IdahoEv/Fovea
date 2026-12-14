"""Pull request entries (`prs[]`) on the workstream record."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fovea.lifecycle import attention
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query as record_query
from fovea.record import write as record_write
from fovea.record.write import Record


def record_pr(
    worktree: str | Path,
    *,
    number: int,
    state: str,
    env: LifecycleEnv,
    url: str = "",
    title: str = "",
    head: str = "",
    head_source: str = "",
    merged_at: str = "",
) -> Record:
    """Add or update one PR entry; a change to it clears workstream alerts about that PR (and `no-pr`)."""
    now = env.now()
    cleared: list[dict[str, Any]] = []

    def mutate(rec: Record) -> Record:
        prs: list[dict[str, Any]] = rec.setdefault("prs", [])
        entry = next((p for p in prs if p.get("number") == number), None)
        if entry is None:
            entry = {"number": number}
            prs.append(entry)
        entry["state"] = state
        for key, value in (("url", url), ("title", title)):
            if value:
                entry[key] = value
        if head:
            entry["head"] = head
            if head_source:
                entry["head_source"] = head_source
        if state == "merged":
            entry["merged_at"] = merged_at or entry.get("merged_at") or now
        else:
            entry.pop("merged_at", None)
        cleared.extend(attention.clear_entries(rec, now=now, subject={"pr": number}))
        for alert in attention.open_entries(rec):
            if alert.get("cause") == "no-pr":
                alert["cleared_at"] = now
                cleared.append(alert)
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=now)
    assert written is not None
    ctx = workstream_lc.telemetry_context(written, workstream_lc.repo_of(worktree))
    attention.emit_closed(env, cleared, cleared_by="subject_changed", resolution="unknown", context=ctx)
    return written


def record_pushed_head(
    worktree: str | Path,
    head: str,
    *,
    env: LifecycleEnv | None = None,
) -> bool:
    """Point each recorded PR at `head` after a push; False when no record or PR is recorded."""
    env = env or LifecycleEnv()
    try:
        read = record_query.read_workstream(worktree)
    except record_query.UnreadableRecord:
        return False
    if read is None:
        return False
    if not any(isinstance(p, dict) and p.get("number") for p in read.record.get("prs", [])):
        return False

    def mutate(rec: Record) -> Record:
        for entry in rec.get("prs", []):
            if isinstance(entry, dict) and entry.get("number"):
                entry["head"] = head
                entry["head_source"] = "push"
        return rec

    record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    return True


def latest(record: Record) -> dict[str, Any] | None:
    prs = [p for p in record.get("prs", []) if isinstance(p, dict)]
    return prs[-1] if prs else None
