"""Cooperative handoff: the lead opens one for a launched session, which claims it once it is working."""

from __future__ import annotations

import os

from fovea.lifecycle import lead
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record import write as record_write
from fovea.record.write import Record


def open_handoff(lead_id: str, launch_id: str, *, env: LifecycleEnv) -> None:
    def mutate(rec: Record | None) -> Record | None:
        if rec is None:
            return None
        rec["handoff_to"] = launch_id
        rec["handoff_pid"] = os.getpid()
        return rec

    record_write.update_session(lead_id, mutate, root=env.state_root, now=env.now())


def cancel(lead_id: str, launch_id: str, *, env: LifecycleEnv) -> bool:
    """Withdraw an unclaimed handoff. False means the new session already claimed it."""
    withdrawn = False

    def mutate(rec: Record | None) -> Record | None:
        nonlocal withdrawn
        if rec is None or rec.get("handoff_to") != launch_id:
            return None
        del rec["handoff_to"]
        rec.pop("handoff_pid", None)
        withdrawn = True
        return rec

    record_write.update_session(lead_id, mutate, root=env.state_root, now=env.now())
    return withdrawn


def _still_waiting(pid: object) -> bool:
    """A killed `fovea handoff` cannot withdraw its offer, so a dead waiter voids it."""
    if not isinstance(pid, int):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _claim(lead_id: str, launch_id: str, env: LifecycleEnv) -> bool:
    """Check and retire in one locked write, so a timeout's `cancel` cannot interleave."""

    def claim(rec: Record) -> bool:
        if rec.get("role") != "lead" or not launch_id or rec.get("handoff_to") != launch_id:
            return False
        if not _still_waiting(rec.get("handoff_pid")):
            return False
        del rec["handoff_to"]
        del rec["handoff_pid"]
        return True

    return lead.retire(lead_id, env=env, claim=claim) is not None


def accept(session_id: str, *, env: LifecycleEnv) -> str:
    """Take the lead if this session was launched by a handoff; "" when it was not."""
    new = query.read_session(session_id, env.state_root)
    if new is None or not new.get("handoff_from"):
        return ""
    old_id = str(new["handoff_from"])
    claimed = _claim(old_id, str(new.get("launch_id", "")), env)

    def forget(rec: Record | None) -> Record | None:
        if rec is None:
            return None
        rec.pop("handoff_from", None)
        return rec

    record_write.update_session(session_id, forget, root=env.state_root, now=env.now())
    if not claimed:
        return (
            f"warning: the handoff from {old_id} is no longer open; this session stays a helper. "
            "Do not move the workstream forward without asking."
        )
    lead.assign_role(session_id, str(new["workstream_id"]), env=env, reason="handoff")
    return f"handoff: accepted from {old_id}"
