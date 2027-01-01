"""The unlinked-record sweep: dead permission alerts are cancelled, throwaway records destroyed."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fovea.lifecycle import attention, throwaway
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record.write import Record


@dataclass
class SweepReport:
    destroyed: list[str] = field(default_factory=list)
    cancelled: list[dict[str, Any]] = field(default_factory=list)


def _dead_permission(record: Record, state: str) -> bool:
    return state in (session_lc.REMOVED, session_lc.NOT_RUNNING) and any(
        entry.get("cause") == "permission" for entry in attention.open_entries(record)
    )


def _cancel_dead_permissions(record: Record, *, env: LifecycleEnv) -> list[dict[str, Any]]:
    # Only `permission` can never be answered on a dead session; every other open cause,
    # derived ones included, follows its own state and keeps its entry.
    keep = tuple({str(e.get("cause")) for e in attention.open_entries(record) if e.get("cause") != "permission"})
    return attention.clear_session(
        str(record["id"]), cleared_by="sweep", resolution="cancelled", env=env, keep=keep
    )


def _gone(record: Record, state: str) -> bool:
    if session_lc.RUNNING == state:
        return False
    if throwaway.is_temp_cwd(str(record.get("cwd", ""))):
        # A scratch-folder record is throwaway even when the check can only say `unknown`.
        return True
    return state in (session_lc.REMOVED, session_lc.NOT_RUNNING) or record.get("state") == "ended"


def run(*, running_check: session_lc.RunningCheck, env: LifecycleEnv) -> SweepReport:
    """Destroy unlinked records whose session is gone. A permission alert on a session confirmed
    not running is cancelled first, so nothing that can never be answered holds a record; other
    alerts keep a record that is not confirmed removed, and a scratch-folder record is gone even
    when the check can only say `unknown`."""
    report = SweepReport()
    for rec in query.list_sessions(env.state_root):
        if rec.get("workstream_id"):
            continue
        sid = str(rec["id"])
        state = running_check(rec)
        if _dead_permission(rec, state):
            report.cancelled.extend(_cancel_dead_permissions(rec, env=env))
            rec = query.read_session(sid, env.state_root) or rec
        if attention.open_entries(rec) and state != session_lc.REMOVED:
            continue
        if not _gone(rec, state):
            continue
        if session_lc.destroy(sid, env=env) is not None:
            report.destroyed.append(sid)
    return report
