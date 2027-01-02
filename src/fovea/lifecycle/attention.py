"""Attention (`[!]`) entries on session and workstream records: raise, clear, and their telemetry."""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

from fovea.lifecycle.context import LifecycleEnv
from fovea.record import write as record_write
from fovea.record.schema import RecordError
from fovea.record.write import Record

SESSION_CAUSES = ("permission", "question", "plan-approval", "design-gate")
WORKSTREAM_CAUSES = ("auth", "reviewer-failed", "review-stalled", "no-pr", "finish-failed", "blocker-closed")
# Follow from the current state, so only a change in that state ends them.
DERIVED_CAUSES = ("ready-to-merge", "quota")


def new_wait_id() -> str:
    return f"w-{secrets.token_hex(4)}"


def open_entries(record: Record) -> list[dict[str, Any]]:
    return [e for e in record.get("attention", []) if isinstance(e, dict) and not e.get("cleared_at")]


def add_entry(
    record: Record,
    *,
    cause: str,
    request: str,
    now: str,
    effort: str = "",
    holds_up: str = "",
    subject: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {"wait_id": new_wait_id(), "cause": cause, "request": request, "since": now}
    if effort:
        entry["effort"] = effort
    if holds_up:
        entry["holds_up"] = holds_up
    if subject:
        entry["subject"] = subject
    record.setdefault("attention", []).append(entry)
    return entry


def clear_entries(
    record: Record,
    *,
    now: str,
    before: str | None = None,
    subject: dict[str, Any] | None = None,
    keep: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Set `cleared_at` on open entries (only those raised before `before`, or about `subject`),
    except those whose cause is in `keep`."""
    cleared: list[dict[str, Any]] = []
    for entry in open_entries(record):
        if before is not None and str(entry.get("since", "")) >= before:
            continue
        if subject is not None and entry.get("subject") != subject:
            continue
        if entry.get("cause") in keep:
            continue
        entry["cleared_at"] = now
        cleared.append(entry)
    return cleared


def emit_opened(env: LifecycleEnv, entry: dict[str, Any], scope: str, context: dict[str, Any]) -> None:
    fields: dict[str, Any] = {"wait_id": entry["wait_id"], "scope": scope, "cause": entry["cause"]}
    for key in ("request", "effort", "subject"):
        if entry.get(key):
            fields[key] = entry[key]
    env.emitter.emit_best_effort("attention.opened", fields, context=context)


def emit_closed(
    env: LifecycleEnv,
    entries: list[dict[str, Any]],
    *,
    cleared_by: str,
    resolution: str,
    context: dict[str, Any],
) -> None:
    for entry in entries:
        env.emitter.emit_best_effort(
            "attention.closed",
            {"wait_id": entry["wait_id"], "cleared_by": cleared_by, "resolution": resolution},
            context=context,
        )


def _session_context(record: Record) -> dict[str, Any]:
    ctx: dict[str, Any] = {"tool": record.get("tool", ""), "session_id": record.get("id", "")}
    for key in ("workstream_id", "repo"):
        if record.get(key):
            ctx[key] = record[key]
    return ctx


def raise_session(
    session_id: str,
    *,
    cause: str,
    request: str,
    env: LifecycleEnv,
    effort: str = "",
    holds_up: str = "",
    activity: str = "waiting",
) -> dict[str, Any]:
    now = env.now()
    raised: dict[str, Any] = {}

    def mutate(rec: Record | None) -> Record | None:
        if rec is None:
            raise RecordError(f"no session record {session_id}")
        raised.update(
            add_entry(rec, cause=cause, request=request, now=now, effort=effort, holds_up=holds_up)
        )
        if activity:
            rec["activity"] = {"value": activity, "updated_at": now}
        return rec

    written = record_write.update_session(session_id, mutate, root=env.state_root, now=now)
    assert written is not None
    emit_opened(env, raised, "session", _session_context(written))
    return raised


def clear_session(
    session_id: str,
    *,
    cleared_by: str,
    resolution: str,
    env: LifecycleEnv,
    before: str | None = None,
    keep: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    now = env.now()
    cleared: list[dict[str, Any]] = []

    def mutate(rec: Record | None) -> Record | None:
        if rec is None:
            return None
        cleared.extend(clear_entries(rec, now=now, before=before, keep=keep))
        return rec if cleared else None

    written = record_write.update_session(session_id, mutate, root=env.state_root, now=now)
    if written is not None:
        emit_closed(env, cleared, cleared_by=cleared_by, resolution=resolution, context=_session_context(written))
    return cleared


def raise_workstream(
    worktree: str | Path,
    *,
    cause: str,
    request: str,
    env: LifecycleEnv,
    subject: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = env.now()
    raised: dict[str, Any] = {}

    def mutate(rec: Record) -> Record:
        raised.update(add_entry(rec, cause=cause, request=request, now=now, subject=subject))
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=now)
    assert written is not None
    emit_opened(env, raised, "workstream", {"workstream_id": written["id"]})
    return raised


def clear_workstream(
    worktree: str | Path,
    *,
    cleared_by: str,
    env: LifecycleEnv,
    subject: dict[str, Any] | None = None,
    resolution: str = "unknown",
    keep: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    now = env.now()
    cleared: list[dict[str, Any]] = []

    def mutate(rec: Record) -> Record | None:
        cleared.extend(clear_entries(rec, now=now, subject=subject, keep=keep))
        return rec if cleared else None

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=now)
    if written is not None:
        emit_closed(env, cleared, cleared_by=cleared_by, resolution=resolution, context={"workstream_id": written["id"]})
    return cleared
