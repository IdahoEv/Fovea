"""Shared lifecycle close path: session teardown, stale-record recovery, and pending index cleanup."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from fovea.lifecycle import attention
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record import write as record_write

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
        session_lc.destroy_for_close(
            sid,
            reason=outcome,
            env=env,
            tickets=tickets if linked else None,
            workstream_id=linked,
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


def mark_pending(
    workstream_id: str,
    cleanup: Record,
    *,
    repo: str,
    env: LifecycleEnv,
    target: str | Path | None = None,
    create_index: bool = False,
) -> Record:
    """Persist close state on the workstream's index entry before a checkout is removed."""
    if create_index:
        if target is None:
            raise ValueError("creating a pending index entry needs a target path")
        record_write.write_index(
            workstream_id, target, root=env.state_root, now=env.now(), repo=repo
        )
    record_write.mark_cleanup(workstream_id, cleanup, root=env.state_root, now=env.now())
    return cleanup


def discard_pending(workstream_id: str, *, env: LifecycleEnv) -> None:
    record_write.clear_cleanup(workstream_id, root=env.state_root, now=env.now())


def close_pending_entry(
    workstream_id: str,
    cleanup: Record,
    *,
    running_check: session_lc.RunningCheck | None = None,
    caller_id: str = "",
    env: LifecycleEnv,
) -> None:
    """Complete a pending close stored on the index entry, preserving its outcome and session links."""
    record = cleanup.get("record") if isinstance(cleanup.get("record"), dict) else None
    outcome = str(cleanup.get("outcome", "finished"))
    pr_state = str(cleanup.get("pr_state", "stale"))
    drop_reason = str(cleanup.get("drop_reason", ""))
    raw_sessions = cleanup.get("session_ids") or []
    raw_links = cleanup.get("session_links")
    links = {
        str(key): str(value)
        for key, value in (raw_links.items() if isinstance(raw_links, dict) else ())
    }
    records = [
        current for sid in raw_sessions if isinstance(sid, str)
        for current in (query.read_session(sid, env.state_root),)
        if current is not None
    ]
    check = running_check or (lambda _record: session_lc.NOT_RUNNING)
    if records:
        close_sessions(
            records,
            workstream_ids=[workstream_id],
            outcome=outcome,
            tickets=workstream_lc.ticket_refs(record) if record else None,
            running_check=check,
            caller_id=caller_id,
            links=links,
            env=env,
        )
    if cleanup.get("handler") == "sessions":
        record_write.remove_index(workstream_id, root=env.state_root)
        return
    close_workstream(
        workstream_id,
        record,
        repo=str(cleanup.get("repo", "")),
        env=env,
        outcome=outcome,
        pr_state=pr_state,
        drop_reason=drop_reason,
    )


def remove_then_complete[T](
    target: Path,
    remove: Callable[[], T],
    *,
    prepare: Callable[[], None],
    complete: Callable[[], None],
    discard: Callable[[], None],
) -> T:
    """Run removal after preparing retryable close state, keeping it if the checkout is already gone."""
    prepare()
    try:
        result = remove()
    except BaseException:
        if target.exists():
            discard()
        raise
    if target.exists():
        discard()
    else:
        complete()
    return result
