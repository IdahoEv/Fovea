"""What a first `fovea finish` and a cleanup retry share: exit codes, hand-offs and the removal guards."""

from __future__ import annotations

import sys
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from fovea.adapters.worktree import git
from fovea.commands import runtime, shadows
from fovea.commands.session import print_closing_notice
from fovea.lifecycle import pipeline as pipeline_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query

Record = runtime.Record
EXIT_OK, EXIT_USAGE, EXIT_STOP, EXIT_HANDOFF, EXIT_BLOCKED = 0, 1, 2, 3, 4
BLOCKER_PATHS_SHOWN = 3


@dataclass
class Reporter:
    out: TextIO
    err: TextIO


def default_reporter() -> Reporter:
    return Reporter(sys.stdout, sys.stderr)


@dataclass(frozen=True)
class FinishRequest:
    dir: str = "."
    branch: str = ""
    ticket_closed: bool = False
    cleanup: str = ""
    session: str = ""
    tool: str = ""
    reporter: Reporter = field(default_factory=default_reporter)
    delete_remote: bool = False
    prune_session_ids: tuple[str, ...] = ()
    prune_session_links: Mapping[str, str] | None = None
    pipeline_timeout: float = pipeline_lc.DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True)
class FinishResult:
    code: int
    reason: str = ""
    removed: bool = False


class Handoff(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def hand_off(reason: str, detail: str, done: list[str], reporter: Reporter) -> FinishResult:
    safe_detail = detail.replace(chr(10), "; ")
    print(f"handoff={reason}", file=reporter.out)
    print(f"detail={safe_detail}", file=reporter.out)
    print(f"done={','.join(done)}", file=reporter.out)
    summary = f"handoff={reason}" + (f" detail={safe_detail}" if safe_detail else "")
    return FinishResult(EXIT_HANDOFF, reason=summary)


def blocked(blocker: str, reporter: Reporter) -> FinishResult:
    print(
        f"blocked: {blocker}; the workstream stays listed with [!] until a retry finds the worktree clean",
        file=reporter.out,
    )
    return FinishResult(EXIT_BLOCKED, reason=f"blocked: {blocker}")


def cleanup_blocker(worktree: Path) -> str:
    """What would stop the worktree's removal, in the words the alert shows; "" when nothing would."""
    changed = git.changed_paths(worktree)
    if changed is None:
        return "git cannot read the worktree's status"
    if not changed:
        return ""
    shown = ", ".join(changed[:BLOCKER_PATHS_SHOWN])
    more = f" (+{len(changed) - BLOCKER_PATHS_SHOWN} more)" if len(changed) > BLOCKER_PATHS_SHOWN else ""
    return f"uncommitted or untracked files: {shown}{more}"


def calling_record(caller: str, worktree: Path, workstream_id: str, env: LifecycleEnv) -> Record | None:
    """The calling session's record when it belongs to this workstream, or is unlinked and inside the worktree."""
    found = query.read_session(caller, env.state_root) if caller else None
    if found is None:
        return None
    linked = found.get("workstream_id")
    return found if linked == workstream_id or (not linked and _inside(found, worktree)) else None


def can_shut_down(caller: Record) -> bool:
    probe = runtime.probe_for(str(caller.get("tool", "")))
    return probe is not None and probe.can_schedule_shutdown


def locked_detail(worktree: Path) -> str:
    return f"{worktree} is locked by an agent-view session; stop it, then `git worktree unlock`"


def sessions_not_stopped(
    caller: str, worktree: Path, workstream_id: str, own: Record | None, env: LifecycleEnv,
    released: Collection[str] = (),
) -> list[str]:
    """Sessions other than the caller that removing the worktree would strand. A linked session in an unknown
    state is finished with its workstream, as is one an earlier attempt already released; any other unlinked
    one inside the worktree is not."""
    check = runtime.running_check(caller)
    own_id = str(own["id"]) if own else ""
    blocking = []
    records = query.list_sessions(env.state_root)
    parked = shadows.find(records).parked
    for rec in records:
        linked = rec.get("workstream_id") == workstream_id
        # The parked session the caller's job came from is the caller's own tab.
        is_caller = own_id and own_id in (rec.get("id"), parked.get(str(rec.get("id"))))
        if is_caller or not (linked or _inside(rec, worktree)):
            continue
        state = check(rec)
        finished = linked or rec.get("id") in released or rec.get("state") == "ended"
        if state == session_lc.RUNNING or (state == session_lc.UNKNOWN and not finished):
            blocking.append(str(rec["id"]))
    return blocking


def stranded_detail(running: list[str]) -> str:
    return f"stop {', '.join(running)} before finishing; removing the worktree would strand them"


def print_closing_notices(session_ids: list[str], reporter: Reporter) -> None:
    for sid in dict.fromkeys(session_ids):
        print_closing_notice(sid, out=reporter.out)


def _inside(rec: Record, folder: Path) -> bool:
    cwd = rec.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        return Path(cwd).resolve().is_relative_to(folder.resolve())
    except OSError:
        return False


def is_registered(base_worktree: str, worktree: Path) -> bool:
    folder = worktree.resolve()
    return any(Path(w.path).resolve() == folder for w in git.list_worktrees(base_worktree, git_dirs=False))
