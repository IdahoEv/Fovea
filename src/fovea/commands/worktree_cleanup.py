"""Shared worktree cleanup: stop and retire sessions, then close records through lifecycle paths."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.commands import landing as collect_landing
from fovea.commands.session import ensure_stopped
from fovea.lifecycle import attention
from fovea.lifecycle import landing as landing_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query

Sessions = tuple[tuple[dict[str, Any], str], ...]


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


def destroy_sessions(sessions: Sessions, *, reason: str, env: LifecycleEnv) -> list[str]:
    """Clear alerts, unlink selected sessions, and destroy their records."""
    destroyed: list[str] = []
    for record, _ in sessions:
        sid = str(record.get("id", ""))
        current = query.read_session(sid, env.state_root)
        if current is None:
            continue
        attention.clear_session(sid, cleared_by="destroyed", resolution="cancelled", env=env)
        if current.get("workstream_id"):
            session_lc.unlink(sid, reason=reason, env=env)
        session_lc.destroy(sid, env=env)
        destroyed.append(sid)
    return destroyed


def outcome_for(worktree: Path, record: dict[str, Any] | None) -> str:
    """`finished` only when the branch has merge proof; every other cleanup closes as `dropped`."""
    if not record:
        return "dropped"
    branch = git.current_branch(worktree)
    recorded = str(record.get("branch") or "")
    if not branch or (recorded and recorded != branch):
        return "dropped"
    try:
        facts = collect_landing.collect(worktree, branch)
        if landing_lc.verdict(facts) == landing_lc.READY:
            return "finished"
    except (git.GitError, OSError, ValueError):
        pass
    return "dropped"


def close_removed(
    workstream_id: str,
    record: dict[str, Any] | None,
    *,
    repo: str,
    outcome: str,
    env: LifecycleEnv,
) -> None:
    workstream_lc.close_removed(
        workstream_id,
        record,
        repo=repo,
        env=env,
        outcome=outcome,
        drop_reason="removed" if outcome == "dropped" else "",
        pr_state="stale",
    )
