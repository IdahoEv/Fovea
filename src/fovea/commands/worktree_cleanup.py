"""Shared worktree cleanup helpers: stop sessions and decide the close outcome."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.commands import landing as collect_landing
from fovea.commands import runtime
from fovea.commands.session import ensure_stopped
from fovea.lifecycle import landing as landing_lc
from fovea.lifecycle import session as session_lc
from fovea.record.schema import utc_now

Sessions = tuple[tuple[dict[str, Any], str], ...]


@dataclass(frozen=True)
class Outcome:
    outcome: str
    pr_state: str = "stale"


def stop_sessions(sessions: Sessions, *, caller_id: str = "") -> str:
    """Stop every session in `sessions`; return the id that could not be stopped, or ""."""
    for record, _ in sessions:
        if runtime.running_check(caller_id)(record) in (session_lc.NOT_RUNNING, session_lc.REMOVED):
            continue
        sid = str(record.get("id", ""))
        rc = ensure_stopped(record, caller_id=caller_id)
        if rc != 0 or runtime.running_check(caller_id)(record) not in (
            session_lc.NOT_RUNNING, session_lc.REMOVED
        ):
            return sid
    return ""


def _record_pr_snapshot(record: dict[str, Any], pr: Any) -> None:
    prs = record.get("prs")
    if not isinstance(prs, list):
        prs = []
        record["prs"] = prs
    entry = next((p for p in prs if isinstance(p, dict) and p.get("number") == pr.number), None)
    if entry is None:
        entry = {"number": pr.number}
        prs.append(entry)
    entry["state"] = pr.state
    for key in ("url", "title", "head"):
        value = getattr(pr, key, "")
        if value:
            entry[key] = value
    if getattr(pr, "head_source", ""):
        entry["head_source"] = pr.head_source
    if pr.state == "merged":
        entry["merged_at"] = pr.merged_at or entry.get("merged_at") or utc_now()
    else:
        entry.pop("merged_at", None)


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
    if facts.pr_lookup_failed:
        return Outcome("dropped", "stale")
    if facts.pr is not None:
        _record_pr_snapshot(record, facts.pr)
    pr_state = "stale" if facts.pr is None and record.get("prs") else "refreshed"
    if landing_lc.verdict(facts) == landing_lc.READY:
        return Outcome("finished", pr_state)
    return Outcome("dropped", pr_state)
