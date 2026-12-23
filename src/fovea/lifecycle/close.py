"""Shared lifecycle close path: session teardown, stale-record recovery, and pending index cleanup."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fovea.lifecycle import attention
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record import write as record_write

Record = dict[str, Any]


class PendingSessionsError(Exception):
    def __init__(self, session_ids: Sequence[str]) -> None:
        self.session_ids = tuple(session_ids)
        super().__init__(
            "session(s) still active; stop them before resuming cleanup: " + ", ".join(self.session_ids)
        )


@dataclass(frozen=True)
class PendingResume:
    obligation: str  # "remove-checkout-and-branch" | "close-records-only" | "destroy-sessions" | "invalid"
    blocked: str = ""


@dataclass(frozen=True)
class ResumeResult:
    blocked: str = ""
    removed: bool = False


@dataclass(frozen=True)
class PendingCleanup:
    handler: str
    record: Record
    repo: str
    base_worktree: str
    branch: str
    head: str
    pr_state: str = "stale"
    kept: tuple[str, ...] = ()
    outcome: str = "finished"
    drop_reason: str = ""
    session_ids: tuple[str, ...] = ()
    session_links: Mapping[str, str] | None = None
    delete_remote: bool = False
    unrecorded: bool = False

    def __post_init__(self) -> None:
        if self.handler not in ("finish", "close", "sessions"):
            raise ValueError(f"unknown pending handler {self.handler!r}")
        if not isinstance(self.record, dict):
            raise ValueError("pending cleanup needs a workstream record")
        for key in ("base_worktree", "branch", "head"):
            if not str(getattr(self, key) or ""):
                raise ValueError(f"pending cleanup needs a non-empty {key}")
        if self.outcome not in ("finished", "dropped"):
            raise ValueError(f"pending outcome must be finished or dropped, got {self.outcome!r}")

    def to_dict(self) -> Record:
        payload = {
            "handler": self.handler,
            "record": self.record,
            "repo": self.repo,
            "base_worktree": self.base_worktree,
            "branch": self.branch,
            "head": self.head,
            "pr_state": self.pr_state,
            "kept": list(self.kept),
            "outcome": self.outcome,
            "drop_reason": self.drop_reason,
            "session_ids": list(self.session_ids),
            "session_links": dict(self.session_links or {}),
            "delete_remote": self.delete_remote,
        }
        if self.unrecorded:
            payload["unrecorded"] = True
        return payload

    @classmethod
    def from_dict(cls, data: Record) -> PendingCleanup:
        session_ids = data.get("session_ids") or []
        kept = data.get("kept") or []
        links = data.get("session_links") or {}
        if not isinstance(session_ids, (list, tuple)) or not all(isinstance(sid, str) for sid in session_ids):
            raise ValueError("pending cleanup session_ids must be strings")
        if not isinstance(kept, (list, tuple)) or not all(isinstance(sid, str) for sid in kept):
            raise ValueError("pending cleanup kept must be strings")
        if not isinstance(links, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in links.items()
        ):
            raise ValueError("pending cleanup session_links must map strings to strings")
        raw_record = data.get("record")
        if not isinstance(raw_record, dict):
            raise ValueError("pending cleanup needs a workstream record")
        record: Record = raw_record
        return cls(
            handler=str(data.get("handler", "")),
            record=record,
            repo=str(data.get("repo", "")),
            base_worktree=str(data.get("base_worktree", "")),
            branch=str(data.get("branch", "")),
            head=str(data.get("head", "")),
            pr_state=str(data.get("pr_state", "stale")),
            kept=tuple(kept),
            outcome=str(data.get("outcome", "finished")),
            drop_reason=str(data.get("drop_reason", "")),
            session_ids=tuple(session_ids),
            session_links={str(k): str(v) for k, v in links.items()},
            delete_remote=bool(data.get("delete_remote", False)),
            unrecorded=bool(data.get("unrecorded", False)),
        )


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


def forget_workstream(workstream_id: str, worktree: str, *, env: LifecycleEnv) -> None:
    """Delete a workstream's record and index entry only: its checkout, branches and PRs stay, and
    linked session records stay but are unlinked."""
    path = Path(worktree)
    closed = (
        workstream_lc.close(path, outcome="dropped", drop_reason="forgotten", env=env)
        if worktree and path.is_dir()
        else None
    )
    if closed is None:
        record = query.read_last_good_record(worktree, workstream_id, root=env.state_root)
        repo = workstream_lc.repo_of(path) if worktree else ""
        workstream_lc.close_removed(
            workstream_id, record, repo=repo, env=env, outcome="dropped", drop_reason="forgotten"
        )
    for session in query.list_sessions(env.state_root):
        if session.get("workstream_id") == workstream_id and session.get("id"):
            session_lc.unlink(str(session["id"]), reason="gone", env=env)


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
    cleanup: PendingCleanup,
    *,
    repo: str,
    env: LifecycleEnv,
    target: str | Path | None = None,
    create_index: bool = False,
) -> Record:
    """Persist validated close state on the index entry before a checkout is removed."""
    payload = cleanup.to_dict()
    if create_index:
        if target is None:
            raise ValueError("creating a pending index entry needs a target path")
        gitdir = paths.git_dir(target) or paths.git_dir(cleanup.base_worktree)
        common_dir = str(paths.common_dir(gitdir)) if gitdir is not None else ""
        record_write.write_index(
            workstream_id, target, root=env.state_root, now=env.now(), repo=repo,
            common_dir=common_dir,
        )
    record_write.mark_cleanup(workstream_id, payload, root=env.state_root, now=env.now())
    return payload


def discard_pending(workstream_id: str, *, env: LifecycleEnv) -> None:
    record_write.clear_cleanup(workstream_id, root=env.state_root, now=env.now())


def remove_pending_entry(workstream_id: str, *, env: LifecycleEnv) -> None:
    record_write.remove_index(workstream_id, root=env.state_root)


def pending_unrecorded_id(target: str | Path, *, env: LifecycleEnv, root: Path | None = None) -> str:
    resolved = Path(target).resolve()
    for entry in query.list_index(root if root is not None else env.state_root):
        cleanup = query.cleanup_of(entry)
        if cleanup and cleanup.get("unrecorded") and Path(str(entry.get("path", ""))).resolve() == resolved:
            return str(entry.get("id", ""))
    return ""


def mark_unrecorded_sessions_pending(
    target: str | Path,
    *,
    base_worktree: str,
    branch: str,
    head: str,
    repo: str,
    sessions: Sequence[Record],
    env: LifecycleEnv,
) -> tuple[str, Record]:
    existing = pending_unrecorded_id(target, env=env)
    workstream_id = existing or record_write.new_workstream_id()
    pending = PendingCleanup(
        handler="sessions",
        record={},
        repo=repo,
        base_worktree=base_worktree,
        branch=branch,
        head=head,
        pr_state="stale",
        outcome="dropped",
        session_ids=tuple(str(session.get("id", "")) for session in sessions if session.get("id")),
        session_links={},
        unrecorded=True,
    )
    payload = mark_pending(
        workstream_id, pending, repo=repo, target=target, create_index=not existing, env=env
    )
    return workstream_id, payload


def owns_saved_session(record: Record, workstream_id: str) -> bool:
    """A saved session belongs to this cleanup unless it now links to another workstream."""
    owner = str(record.get("workstream_id") or "")
    return not owner or owner == workstream_id


def pending_resume(cleanup: Record, target: Path) -> PendingResume:
    """One dispatcher for what a pending cleanup still owes and whether it may proceed."""
    handler = cleanup.get("handler")
    present = target.exists()
    if handler not in ("finish", "close", "sessions"):
        return PendingResume("invalid", f"unknown pending cleanup handler {handler!r}")
    try:
        PendingCleanup.from_dict(cleanup)
    except ValueError as exc:
        return PendingResume("invalid", f"invalid pending cleanup: {exc}")
    if handler == "finish":
        return PendingResume("remove-checkout-and-branch")
    if handler == "sessions":
        if present:
            return PendingResume(
                "destroy-sessions",
                f"{target} still exists; finish removing the checkout before closing sessions",
            )
        return PendingResume("destroy-sessions")
    if present:
        return PendingResume(
            "close-records-only",
            f"{target} still exists; rerun `fovea worktree remove` before closing its records",
        )
    return PendingResume("close-records-only")


def close_pending_entry(
    workstream_id: str,
    cleanup: Record,
    *,
    running_check: session_lc.RunningCheck,
    caller_id: str = "",
    env: LifecycleEnv,
) -> None:
    """Complete a pending close stored on the index entry, preserving its outcome and session links."""
    raw_record = cleanup.get("record")
    record: Record | None = raw_record if isinstance(raw_record, dict) else None
    outcome = str(cleanup.get("outcome", "finished"))
    pr_state = str(cleanup.get("pr_state", "stale"))
    drop_reason = str(cleanup.get("drop_reason", ""))
    raw_sessions = cleanup.get("session_ids") or []
    raw_links = cleanup.get("session_links")
    links = {
        str(key): str(value)
        for key, value in (raw_links.items() if isinstance(raw_links, dict) else ())
    }
    linked_ids = [
        str(session.get("id", "")) for session in query.list_sessions(env.state_root)
        if session.get("workstream_id") == workstream_id and session.get("id")
    ]
    session_ids = list(dict.fromkeys([
        *(sid for sid in raw_sessions if isinstance(sid, str)),
        *linked_ids,
    ]))
    records = [
        current for sid in session_ids
        for current in (query.read_session(sid, env.state_root),)
        if current is not None and owns_saved_session(current, workstream_id)
    ]
    if records:
        active = [
            str(record.get("id", "")) for record in records
            if running_check(record) not in (session_lc.NOT_RUNNING, session_lc.REMOVED)
        ]
        if active:
            raise PendingSessionsError(active)
        close_sessions(
            records,
            workstream_ids=[workstream_id],
            outcome=outcome,
            tickets=workstream_lc.ticket_refs(record) if record else None,
            running_check=running_check,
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


def resume_pending(
    workstream_id: str,
    cleanup: Record,
    target: str | Path,
    *,
    running_check: session_lc.RunningCheck,
    caller_id: str = "",
    env: LifecycleEnv,
    delete_branch: Callable[[str, str, str], str] | None = None,
) -> ResumeResult:
    """Shared pending-cleanup executor: validate the obligation, refuse blocked work, then close."""
    disposition = pending_resume(cleanup, Path(target))
    if disposition.blocked:
        return ResumeResult(blocked=disposition.blocked)
    if disposition.obligation == "remove-checkout-and-branch":
        if delete_branch is None:
            return ResumeResult(blocked="pending cleanup needs branch deletion handling")
        failure = delete_branch(
            str(cleanup.get("base_worktree", "")),
            str(cleanup.get("branch", "")),
            str(cleanup.get("head", "")),
        )
        if failure:
            return ResumeResult(blocked=f"worktree removed; branch not deleted: {failure}")
    try:
        close_pending_entry(
            workstream_id,
            cleanup,
            running_check=running_check,
            caller_id=caller_id,
            env=env,
        )
    except PendingSessionsError as exc:
        return ResumeResult(blocked=str(exc))
    return ResumeResult(removed=True)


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
