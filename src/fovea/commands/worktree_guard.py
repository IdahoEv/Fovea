"""Fovea state attached to a worktree, and the guards that keep its removal from orphaning that state."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from fovea.lifecycle import attention
from fovea.lifecycle import session as session_lc
from fovea.record import paths, query


@dataclass(frozen=True)
class Guard:
    kind: str
    summary: str
    detail: str


@dataclass(frozen=True)
class Attachments:
    folder: Path
    entries: tuple[query.WorkstreamEntry, ...] = ()
    record: dict[str, Any] | None = None
    record_file: bool = False
    record_error: str = ""
    sessions: tuple[tuple[dict[str, Any], str], ...] = ()
    alerts: int = 0
    pending: bool = False

    @property
    def workstream_ids(self) -> tuple[str, ...]:
        ids = [entry.id for entry in self.entries]
        record_id = self.record.get("id") if isinstance(self.record, dict) else None
        if isinstance(record_id, str):
            ids.append(record_id)
        return tuple(dict.fromkeys(value for value in ids if value))

    @property
    def has_workstream(self) -> bool:
        return bool(self.entries or self.record_file or self.record)

    @property
    def session_ids(self) -> tuple[str, ...]:
        return tuple(str(record.get("id", "")) for record, _ in self.sessions)


def inside_folder(record: dict[str, Any], folder: Path) -> bool:
    cwd = record.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        return Path(cwd).resolve().is_relative_to(folder)
    except (OSError, ValueError):
        return False


def _resolved(path: str | Path) -> Path:
    try:
        return Path(path).resolve()
    except (OSError, ValueError):
        return Path(path).absolute()


def inspect_attachments(
    folder: Path,
    host: query.HostState,
    check: session_lc.RunningCheck,
    *,
    root: Path | None = None,
) -> Attachments:
    resolved = _resolved(folder)
    entries = tuple(
        entry for entry in host.workstreams
        if entry.path and _resolved(entry.path) == resolved
        and not (isinstance(entry.cleanup, dict) and entry.cleanup.get("unrecorded"))
    )
    record = next((entry.record for entry in entries if entry.record is not None), None)
    record_error = next(
        (entry.reason for entry in entries if entry.status == "unreadable" and entry.reason), ""
    )
    record_file = False
    if not entries and resolved.is_dir():
        try:
            read = query.read_workstream(resolved, root=root)
        except query.UnreadableRecord as exc:
            record_error = exc.reason
            record_file = paths.workstream_path(resolved).is_file()
        else:
            if read is not None:
                record = read.record
                record_file = True
    elif entries:
        record_file = paths.workstream_path(resolved).is_file()
    workstream_ids = {entry.id for entry in entries}
    if isinstance(record, dict) and isinstance(record.get("id"), str) and record["id"]:
        workstream_ids.add(record["id"])
    sessions: list[tuple[dict[str, Any], str]] = []
    for session in host.sessions:
        linked = bool(session.get("workstream_id")) and session.get("workstream_id") in workstream_ids
        if linked or inside_folder(session, resolved):
            sessions.append((session, check(session)))
    sessions.sort(key=lambda pair: str(pair[0].get("id", "")))
    alerts = len(attention.open_entries(record)) if isinstance(record, dict) else 0
    alerts += sum(len(attention.open_entries(record)) for record, _ in sessions)
    return Attachments(
        folder=resolved,
        entries=entries,
        record=record,
        record_file=record_file,
        record_error=record_error,
        sessions=tuple(sessions),
        alerts=alerts,
        pending=any(entry.cleanup is not None for entry in entries),
    )


def without_caller(attached: Attachments, session_id: str) -> Attachments:
    """Claude asks for removal from a session that may sit inside the worktree. Its own record holds
    nothing to orphan unless it is linked or has open alerts."""
    kept = tuple(
        (record, state)
        for record, state in attached.sessions
        if record.get("id") != session_id or record.get("workstream_id") or attention.open_entries(record)
    )
    return replace(attached, sessions=kept)


def collect_guards(
    attached: Attachments,
    *,
    changed: list[str] | None,
    locked: bool,
) -> list[Guard]:
    out: list[Guard] = []
    active = tuple(
        (record, state)
        for record, state in attached.sessions
        if state not in (session_lc.NOT_RUNNING, session_lc.REMOVED)
    )
    inert = tuple(
        (record, state)
        for record, state in attached.sessions
        if state in (session_lc.NOT_RUNNING, session_lc.REMOVED)
    )
    if active:
        ids = ", ".join(f"{record.get('id', '')} ({state})" for record, state in active)
        out.append(Guard("active_session", f"active session {ids}", f"active session(s) use this worktree: {ids}"))
    if inert:
        ids = ", ".join(str(record.get("id", "")) for record, _ in inert)
        out.append(Guard("session", f"session record {ids}", f"session record(s) use this worktree: {ids}"))
    if attached.pending:
        ids = ", ".join(attached.workstream_ids) or "workstream"
        out.append(Guard("pending", f"cleanup pending for {ids}", f"cleanup pending for {ids}; run fovea finish"))
    elif attached.has_workstream:
        ids = ", ".join(attached.workstream_ids) or "record"
        out.append(Guard("workstream", f"recorded workstream {ids}", f"recorded workstream {ids} points at this worktree"))
    if attached.alerts:
        count = attached.alerts
        out.append(Guard("alerts", f"{count} open alert(s)", f"{count} open alert(s) belong to this worktree"))
    if attached.record_error:
        out.append(Guard("record_error", f"unreadable workstream record: {attached.record_error}", attached.record_error))
    if changed is None:
        out.append(Guard("status", "git cannot read the worktree's status", "git cannot read the worktree's status"))
    elif changed:
        shown = ", ".join(changed[:3])
        more = f" (+{len(changed) - 3} more)" if len(changed) > 3 else ""
        out.append(Guard("dirty", f"dirty: {len(changed)} uncommitted or untracked path(s)", f"uncommitted or untracked files: {shown}{more}"))
    if locked:
        detail = f"{attached.folder} is locked; stop the session and run `git worktree unlock {attached.folder}`"
        out.append(Guard("locked", "locked", detail))
    return out


def cleanup_blockers(guards: list[Guard]) -> list[Guard]:
    blocking = {"dirty", "locked", "record_error", "status", "pending"}
    return [guard for guard in guards if guard.kind in blocking]


def guard_summary(guards: list[Guard]) -> str:
    return "; ".join(guard.summary for guard in guards)
