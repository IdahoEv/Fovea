"""Shared lifecycle close path: session teardown, stale-record recovery, and pending cleanup."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from fovea.lifecycle import attention
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import files, paths, query

Record = dict[str, Any]


def release_for_close(
    workstream_id: str,
    *,
    outcome: str,
    running_check: session_lc.RunningCheck,
    env: LifecycleEnv,
    tickets: list[dict[str, str]] | None = None,
    caller_id: str = "",
) -> session_lc.ReleaseReport:
    return session_lc.release_for_close(
        workstream_id,
        outcome=outcome,
        running_check=running_check,
        env=env,
        tickets=tickets,
        caller_id=caller_id,
    )


def close_sessions(
    records: Iterable[Record],
    *,
    workstream_ids: Sequence[str] = (),
    outcome: str,
    tickets: list[dict[str, str]] | None = None,
    running_check: session_lc.RunningCheck,
    caller_id: str = "",
    links: Mapping[str, str] | None = None,
    env: LifecycleEnv,
) -> None:
    """Clear alerts, release linked sessions through finish's close path, then destroy any left."""
    rows = list(records)
    for record in rows:
        attention.clear_session(
            str(record.get("id", "")), cleared_by="destroyed", resolution="cancelled", env=env
        )
    for workstream_id in workstream_ids:
        release_for_close(
            workstream_id,
            outcome=outcome,
            running_check=running_check,
            env=env,
            tickets=tickets,
            caller_id=caller_id,
        )
    links = links or {}
    for record in rows:
        sid = str(record.get("id", ""))
        linked = str(record.get("workstream_id") or links.get(sid, ""))
        override = linked if not record.get("workstream_id") else ""
        session_lc.destroy_for_close(
            sid,
            reason=outcome,
            env=env,
            tickets=tickets if linked else None,
            workstream_id=override,
        )


def close_workstream(
    workstream_id: str,
    record: Record | None,
    *,
    repo: str,
    env: LifecycleEnv,
    outcome: str = "dropped",
    pr_state: str = "stale",
    drop_reason: str = "",
) -> None:
    workstream_lc.close_removed(
        workstream_id,
        record,
        repo=repo,
        env=env,
        outcome=outcome,
        pr_state=pr_state,
        drop_reason=drop_reason,
    )


def stale_record(
    worktree: str | Path,
    workstream_id: str,
    sessions: Iterable[Record] = (),
    *,
    root: Path | None = None,
) -> tuple[Record | None, str]:
    """Recover a gone workstream's last-good record and the repo from its attached session records."""
    record = query.read_last_good_record(worktree, workstream_id, root=root)
    repo = next((str(session.get("repo")) for session in sessions if session.get("repo")), "")
    return record, repo


@dataclass(frozen=True)
class PendingClose:
    target: str
    branch: str
    repo: str
    outcome: str
    pr_state: str
    drop_reason: str
    records: tuple[tuple[str, Record | None], ...]
    session_links: tuple[tuple[str, str], ...]
    session_ids: tuple[str, ...]

    @property
    def workstream_ids(self) -> tuple[str, ...]:
        return tuple(workstream_id for workstream_id, _ in self.records)

    def tickets(self) -> list[dict[str, str]] | None:
        for _, record in self.records:
            if record:
                return workstream_lc.ticket_refs(record)
        return None


def _pending_data(pending: PendingClose) -> Record:
    return {
        "schema_version": 0,
        "target": pending.target,
        "branch": pending.branch,
        "repo": pending.repo,
        "outcome": pending.outcome,
        "pr_state": pending.pr_state,
        "drop_reason": pending.drop_reason,
        "records": [{"id": workstream_id, "record": record} for workstream_id, record in pending.records],
        "session_links": [
            {"session_id": session_id, "workstream_id": workstream_id}
            for session_id, workstream_id in pending.session_links
        ],
        "session_ids": list(pending.session_ids),
    }


def _pending_from_data(data: Any) -> PendingClose | None:
    if not isinstance(data, dict) or data.get("schema_version") != 0:
        return None
    if not isinstance(data.get("target"), str) or not isinstance(data.get("outcome"), str):
        return None
    raw_records = data.get("records")
    raw_links = data.get("session_links")
    raw_sessions = data.get("session_ids")
    if not isinstance(raw_records, list) or not isinstance(raw_links, list) or not isinstance(raw_sessions, list):
        return None
    records: list[tuple[str, Record | None]] = []
    for item in raw_records:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            return None
        record = item.get("record")
        if record is not None and not isinstance(record, dict):
            return None
        records.append((item["id"], record))
    links: list[tuple[str, str]] = []
    for item in raw_links:
        if not isinstance(item, dict) or not isinstance(item.get("session_id"), str) or not isinstance(item.get("workstream_id"), str):
            return None
        links.append((item["session_id"], item["workstream_id"]))
    if not all(isinstance(value, str) for value in raw_sessions):
        return None
    return PendingClose(
        target=data["target"],
        branch=str(data.get("branch", "")),
        repo=str(data.get("repo", "")),
        outcome=data["outcome"],
        pr_state=str(data.get("pr_state", "stale")),
        drop_reason=str(data.get("drop_reason", "")),
        records=tuple(records),
        session_links=tuple(links),
        session_ids=tuple(raw_sessions),
    )


def prepare_pending(
    target: str | Path,
    *,
    branch: str,
    repo: str,
    workstreams: Iterable[tuple[str, Record | None]] = (),
    sessions: Iterable[Record] = (),
    outcome: str,
    pr_state: str = "stale",
    drop_reason: str = "",
    env: LifecycleEnv,
) -> PendingClose:
    """Persist what closing needs before the checkout is removed."""
    rows = list(sessions)
    links = tuple(
        (str(record.get("id", "")), str(record["workstream_id"]))
        for record in rows
        if record.get("workstream_id")
    )
    pending = PendingClose(
        target=str(Path(target).resolve()),
        branch=branch,
        repo=repo,
        outcome=outcome,
        pr_state=pr_state,
        drop_reason=drop_reason,
        records=tuple(workstreams),
        session_links=links,
        session_ids=tuple(str(record.get("id", "")) for record in rows),
    )
    save_pending(pending, env=env)
    return pending


def save_pending(pending: PendingClose, *, env: LifecycleEnv) -> Path:
    path = paths.pending_close_path(pending.target, env.state_root)
    files.atomic_write_json(path, _pending_data(pending), root=env.state_root)
    return path


def load_pending(target: str | Path, *, env: LifecycleEnv) -> PendingClose | None:
    path = paths.pending_close_path(target, env.state_root)
    if not path.is_file():
        return None
    try:
        data = files.read_json(path)
    except (OSError, ValueError):
        return None
    return _pending_from_data(data)


def list_pending(*, env: LifecycleEnv) -> list[PendingClose]:
    directory = paths.pending_close_dir(env.state_root)
    if not directory.is_dir():
        return []
    pending: list[PendingClose] = []
    for path in sorted(directory.glob("*.json")):
        try:
            parsed = _pending_from_data(files.read_json(path))
        except (OSError, ValueError):
            continue
        if parsed is not None:
            pending.append(parsed)
    return pending


def discard_pending(target: str | Path, *, env: LifecycleEnv) -> None:
    paths.pending_close_path(target, env.state_root).unlink(missing_ok=True)


def complete_pending(
    pending: PendingClose,
    *,
    running_check: session_lc.RunningCheck,
    caller_id: str = "",
    env: LifecycleEnv,
) -> None:
    """Finish closing a removed checkout, persisting progress so a retry can resume."""
    if pending.session_ids:
        records = [
            record for sid in pending.session_ids
            if (record := query.read_session(sid, env.state_root)) is not None
        ]
        close_sessions(
            records,
            workstream_ids=pending.workstream_ids,
            outcome=pending.outcome,
            tickets=pending.tickets(),
            running_check=running_check,
            caller_id=caller_id,
            links=dict(pending.session_links),
            env=env,
        )
        pending = replace(pending, session_ids=())
        if not pending.records:
            discard_pending(pending.target, env=env)
            return
        save_pending(pending, env=env)
    if not pending.records:
        discard_pending(pending.target, env=env)
        return
    remaining = list(pending.records)
    while remaining:
        workstream_id, record = remaining.pop(0)
        close_workstream(
            workstream_id,
            record,
            repo=pending.repo,
            env=env,
            outcome=pending.outcome,
            pr_state=pending.pr_state,
            drop_reason=pending.drop_reason,
        )
        if remaining:
            pending = replace(pending, records=tuple(remaining))
            save_pending(pending, env=env)
        else:
            discard_pending(pending.target, env=env)
