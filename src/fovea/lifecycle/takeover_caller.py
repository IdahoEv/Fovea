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

    def worktree_native_ids(self, worktree: Path) -> list[str]:
        """Native IDs the agent itself lists for the worktree."""
        ...

    def hidden_native_ids(self) -> set[str]:
        """Processes the agent runs that no one is using."""
        ...

    def running_state(self, record: Record, caller_native_id: str = "") -> str: ...


def _in_worktree(record: Record, worktree: Path) -> bool:
    cwd = record.get("cwd")
    root = paths.find_worktree_root(cwd) if isinstance(cwd, str) and cwd else None
    return root is not None and root.resolve() == worktree


def _candidates(worktree: Path, probe: WorktreeProbe, env: LifecycleEnv) -> tuple[list[Record], list[Record]]:
    """Recorded sessions, and listed ones that have no record yet."""
    listed = probe.worktree_native_ids(worktree)
    hidden = probe.hidden_native_ids()
    of_tool = [r for r in query.list_sessions(env.state_root) if r.get("tool") == probe.tool]
    recorded = [
        r for r in of_tool
        if not r.get("parent_id") and r.get("native_id") not in hidden
        and (r.get("native_id") in listed or _in_worktree(r, worktree))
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


def find_caller(worktree: Path, probe: WorktreeProbe, env: LifecycleEnv) -> str:
    """The native ID of the one live session of this tool in the worktree. Writes nothing."""
    worktree = worktree.resolve()
    recorded, unrecorded = _candidates(worktree, probe, env)
    states = {r["id"]: probe.running_state(r) for r in [*recorded, *unrecorded]}
    tiers = (
        [r for r in [*recorded, *unrecorded] if states[r["id"]] == session_lc.RUNNING],
        [r for r in recorded if r.get("state") == "open" and states[r["id"]] == session_lc.UNKNOWN],
        [r for r in unrecorded if states[r["id"]] == session_lc.UNKNOWN],
    )
    found = next((tier for tier in tiers if tier), [])
    if len(found) == 1:
        return str(found[0]["native_id"])
    if not found:
        raise session_lc.CallingSessionError(f"no live {probe.tool} session found in {worktree}; {_NAMING}")
    ids = tuple(sorted(str(r["id"]) for r in found))
    raise session_lc.CallingSessionError(
        f"several live {probe.tool} sessions in {worktree}: {', '.join(ids)}; {_NAMING}", ids
    )
