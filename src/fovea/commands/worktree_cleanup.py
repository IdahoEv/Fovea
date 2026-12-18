"""Shared worktree cleanup: stop sessions, clear alerts, and close records through lifecycle paths."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.commands import landing as collect_landing
from fovea.commands import runtime
from fovea.commands.session import ensure_stopped
from fovea.lifecycle import attention
from fovea.lifecycle import landing as landing_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv

Sessions = tuple[tuple[dict[str, Any], str], ...]


@dataclass(frozen=True)
class Outcome:
    outcome: str
    pr_state: str = "stale"


def stop_sessions(sessions: Sessions, *, caller_id: str = "") -> str:
    """Stop every session in `sessions`; return the id that could not be stopped, or ""."""
    for record, state in sessions:
        if state in (session_lc.NOT_RUNNING, session_lc.REMOVED):
            continue
        sid = str(record.get("id", ""))
        rc = ensure_stopped(record, caller_id=caller_id)
        if rc != 0:
            return sid
    return ""


def close_sessions(
    sessions: Sessions,
    *,
    workstream_ids: Sequence[str] = (),
    outcome: str,
    tickets: list[dict[str, str]] | None = None,
    caller_id: str = "",
    env: LifecycleEnv,
) -> None:
    """Clear alerts, release linked sessions through finish's close path, then destroy any left."""
    for record, _ in sessions:
        attention.clear_session(
            str(record.get("id", "")), cleared_by="destroyed", resolution="cancelled", env=env
        )
    for workstream_id in workstream_ids:
        session_lc.release_for_close(
            workstream_id,
            outcome=outcome,
            running_check=runtime.running_check(caller_id),
            env=env,
            tickets=tickets,
            caller_id=caller_id,
        )
    for record, _ in sessions:
        session_lc.destroy_for_close(
            str(record.get("id", "")), reason=outcome, env=env, tickets=tickets
        )


def outcome_for(worktree: Path, record: dict[str, Any] | None) -> Outcome:
    """`finished` only when the branch has merge proof; every other cleanup closes as `dropped`."""
    if not record:
        return Outcome("dropped")
    branch = git.current_branch(worktree)
    recorded = str(record.get("branch") or "")
    if not branch or (recorded and recorded != branch):
        return Outcome("dropped")
    try:
        facts = collect_landing.collect(worktree, branch)
    except (git.GitError, OSError, ValueError):
        return Outcome("dropped")
    pr_state = "stale" if facts.pr_lookup_failed else "refreshed"
    if landing_lc.verdict(facts) == landing_lc.READY:
        return Outcome("finished", pr_state)
    return Outcome("dropped", pr_state)
