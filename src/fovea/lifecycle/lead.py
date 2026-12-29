"""Lead check, role assignment, and takeover for a workstream's lead session."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fovea.lifecycle import attention
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record import write as record_write
from fovea.record.write import Record

ASK_RESUME = "I can't find a lead session for this worktree. Shall I take that role?"
ASK_GOVERNOR = "I can't find a lead session for this worktree. Shall I start a new one for you?"


@dataclass(frozen=True)
class LeadCheck:
    outcome: str  # "is_lead" | "took" | "running" | "ask" | "stopped"
    lead_id: str = ""
    message: str = ""


def leads_of(workstream_id: str, env: LifecycleEnv) -> list[Record]:
    return [
        rec
        for rec in query.list_sessions(env.state_root)
        if rec.get("workstream_id") == workstream_id and rec.get("role") == "lead"
    ]


def assign_role(session_id: str, workstream_id: str, *, env: LifecycleEnv, reason: str) -> Record:
    """Make `session_id` the workstream's lead and every other lead record a helper."""
    return session_lc.link(session_id, workstream_id, "lead", reason=reason, env=env)


def check(
    workstream_id: str,
    *,
    caller_session_id: str,
    running_check: session_lc.RunningCheck,
    env: LifecycleEnv,
    unattended: bool = False,
) -> LeadCheck:
    """Run when a session is asked to resume work in a workstream (never on session start)."""
    leads = [rec for rec in leads_of(workstream_id, env) if rec["id"] != caller_session_id]
    caller = query.read_session(caller_session_id, env.state_root)
    if not leads and caller is not None and caller.get("workstream_id") == workstream_id and caller.get("role") == "lead":
        return LeadCheck("is_lead", caller_session_id)
    if not leads:
        if unattended:
            return LeadCheck("stopped", "", ASK_RESUME)
        return LeadCheck("ask", "", ASK_RESUME)
    lead = leads[-1]
    state = running_check(lead)
    ended_and_idle = lead.get("state") == "ended" and state != session_lc.RUNNING
    if ended_and_idle or state in (session_lc.NOT_RUNNING, session_lc.REMOVED):
        assign_role(caller_session_id, workstream_id, env=env, reason="lead_check")
        return LeadCheck("took", lead["id"], f"Took over as lead from {lead['id']}, which is not running.")
    if state == session_lc.RUNNING:
        return LeadCheck("running", lead["id"], f"Lead {lead['id']} is running; leaving it in place.")
    if unattended:
        return LeadCheck("stopped", lead["id"], ASK_RESUME)
    return LeadCheck("ask", lead["id"], ASK_RESUME)


def _mark_replaced(now: str, cleared: list[dict[str, Any]]) -> Callable[[Record | None], Record | None]:
    def mutate(rec: Record | None) -> Record | None:
        if rec is None:
            return None
        rec["state"] = "ended"
        rec["end_reason"] = "replaced"
        cleared.extend(attention.clear_entries(rec, now=now))
        return rec

    return mutate


def retire(
    session_id: str, *, env: LifecycleEnv, claim: Callable[[Record], bool] = lambda _rec: True
) -> Record | None:
    """Mark a lead `ended`/`replaced` and clear its alerts, unless `claim` rejects the locked record."""
    now = env.now()
    cleared: list[dict[str, Any]] = []
    mark = _mark_replaced(now, cleared)

    def mutate(rec: Record | None) -> Record | None:
        return mark(rec) if rec is not None and claim(rec) else None

    written = record_write.update_session(session_id, mutate, root=env.state_root, now=now)
    if written is not None:
        attention.emit_closed(
            env,
            cleared,
            cleared_by="lead_replaced",
            resolution="cancelled",
            context=session_lc.session_context(written),
        )
    return written


def begin_takeover(workstream_id: str, *, env: LifecycleEnv, keep: str = "") -> list[Record]:
    """Mark the current lead(s) `ended`/`replaced` and clear their earlier alerts, keeping `role: lead`
    so a failed launch leaves them findable. The new lead's record demotes them when it is created.
    `keep` is a lead that is itself taking over and stays open."""
    replaced = [retire(lead["id"], env=env) for lead in leads_of(workstream_id, env) if lead["id"] != keep]
    return [rec for rec in replaced if rec is not None]
