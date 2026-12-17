"""A finished workstream whose checkout is still to be removed. The state is kept in the open index entry,
which outlives the worktree."""

from __future__ import annotations

from typing import Any

from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record import write as record_write


def mark(workstream_id: str, cleanup: dict[str, Any], *, env: LifecycleEnv) -> None:
    record_write.mark_cleanup(workstream_id, cleanup, root=env.state_root, now=env.now())


def reopen(workstream_id: str, *, env: LifecycleEnv) -> None:
    """The checkout holds work the finish never proved, so the workstream is active again."""
    record_write.clear_cleanup(workstream_id, root=env.state_root, now=env.now())


def pending(env: LifecycleEnv) -> list[query.WorkstreamEntry]:
    return [query.load_workstream_entry(e) for e in query.list_index(env.state_root) if query.cleanup_of(e)]


def complete(workstream_id: str, cleanup: dict[str, Any], *, env: LifecycleEnv) -> None:
    """Log the close and drop the index entry, once the checkout and branch are gone."""
    workstream_lc.close_removed(
        workstream_id,
        cleanup["record"],
        repo=str(cleanup.get("repo", "")),
        env=env,
        outcome="finished",
        pr_state=str(cleanup.get("pr_state", "stale")),
    )
