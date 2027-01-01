"""Which session in a worktree is asking to take over, when nothing names it (ADR-0004).

Only an explicit `takeover --here` looks at the worktree; a session's `cwd` alone never links it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record.write import Record

_NAMING = "pass --session <tool>-<native_id> naming the calling (new) session, not the lead being replaced"


class WorktreeProbe(Protocol):
    tool: str
    unknown_may_be_live: bool

    def worktree_native_ids(self, worktree: Path) -> list[str] | None:
        """Native IDs the agent itself lists for the worktree, newest first where it knows; None if unreadable."""
        ...

    def hidden_native_ids(self) -> set[str]:
        """Sessions with a process that no one is using."""
        ...

    def running_state(self, record: Record, caller_native_id: str = "") -> str: ...


def _in_worktree(record: Record, worktree: Path) -> bool:
    cwd = record.get("cwd")
    return isinstance(cwd, str) and bool(cwd) and paths.in_worktree(cwd, worktree)


def _candidates(
    worktree: Path, probe: WorktreeProbe, listed: list[str], env: LifecycleEnv,
) -> tuple[list[Record], list[Record]]:
    """Recorded sessions, and listed ones that have no record yet."""
    hidden = probe.hidden_native_ids()
    of_tool = [r for r in query.list_sessions(env.state_root) if r.get("tool") == probe.tool]
    recorded = [
        r for r in of_tool
        if not r.get("parent_id") and r.get("native_id") not in hidden
        # An ended record can share its successor's process, so only the tool's listing vouches for it.
        and (r.get("native_id") in listed or (r.get("state") != "ended" and _in_worktree(r, worktree)))
    ]
    known = {r.get("native_id") for r in of_tool} | hidden
    unrecorded = [
        {
            "id": session_lc.session_id_of(probe.tool, native), "tool": probe.tool,
            "native_id": native, "cwd": str(worktree),
        }
        for native in listed if native not in known
    ]
    return recorded, unrecorded


def _uncheckable(
    recorded: list[Record], unrecorded: list[Record], states: dict[str, str], listed: list[str],
) -> list[Record]:
    """A record outranks unrecorded history only when it is also the newest session listed."""
    opened = [r for r in recorded if r.get("state") == "open" and states[r["id"]] == session_lc.UNKNOWN]
    if len(opened) == 1 and listed[:1] == [opened[0].get("native_id")]:
        return opened
    return [*opened, *(r for r in unrecorded if states[r["id"]] == session_lc.UNKNOWN)]


def find_caller(worktree: Path, probe: WorktreeProbe, env: LifecycleEnv) -> str:
    """The native ID of the one live session of this tool in the worktree. Writes nothing."""
    worktree = worktree.resolve()
    listed = probe.worktree_native_ids(worktree)
    recorded, unrecorded = _candidates(worktree, probe, listed or [], env)
    states = {r["id"]: probe.running_state(r) for r in [*recorded, *unrecorded]}
    found = [r for r in [*recorded, *unrecorded] if states[r["id"]] == session_lc.RUNNING]
    if not found and listed is None:
        raise session_lc.CallingSessionError(f"could not list {probe.tool} sessions in {worktree}; {_NAMING}")
    if not found and probe.unknown_may_be_live:
        found = _uncheckable(recorded, unrecorded, states, listed or [])
    if len(found) == 1:
        return str(found[0]["native_id"])
    if not found:
        raise session_lc.CallingSessionError(f"no live {probe.tool} session found in {worktree}; {_NAMING}")
    ids = tuple(sorted(str(r["id"]) for r in found))
    raise session_lc.CallingSessionError(
        f"several live {probe.tool} sessions in {worktree}: {', '.join(ids)}; {_NAMING}", ids
    )
