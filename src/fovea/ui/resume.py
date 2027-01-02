"""What `fovea resume` does with a jump target."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

from fovea.ui import jump

# Open a live view; resume; ask first; have the owning host do it; run nothing.
VIEW, RUN, CONFIRM, REMOTE, REFUSE = "view", "run", "confirm", "remote", "refuse"


@dataclass(frozen=True)
class Plan:
    kind: str
    argv: tuple[str, ...] = ()
    folder: str = ""
    reason: str = ""
    warning: str = ""
    command: str = ""
    # Nothing shows the session is stopped, so a person has to agree to resume it.
    confirm: bool = False


def decide(
    target: jump.Target,
    *,
    argv: tuple[str, ...],
    cwd: str,
    running: str,
    ended: bool,
    machine: str = "",
    stale: str = "",
) -> Plan:
    def plan(
        kind: str, run: tuple[str, ...] = (), folder: str = "", reason: str = "", confirm: bool = False
    ) -> Plan:
        command = target.command or shlex.join(run)
        return Plan(kind, run, folder, reason or target.reason, target.warning, command, confirm)

    if stale:
        return plan(REFUSE)
    if target.terminal:
        return plan(VIEW, ("hc", "attach", target.terminal))
    if target.argv and machine:
        return plan(REMOTE)
    if target.argv:
        # OpenCode takes its project from the folder; `claude attach` works from anywhere.
        if target.argv[0] == "claude" or target.folder:
            return plan(VIEW, target.argv, target.folder)
        return plan(REFUSE, reason=f"its folder {cwd} is gone")
    if not argv:
        return plan(REFUSE)
    if running == "removed":
        return plan(REFUSE, reason="the agent no longer has this session")
    if running == "running":
        return plan(REFUSE)
    # The owning host checks its own folder, and asks there about an unchecked state.
    unchecked = not (ended or running == "not_running")
    if machine:
        return plan(REMOTE, confirm=unchecked)
    if not (cwd and Path(cwd).is_dir()):
        return plan(REFUSE, reason=f"its folder {cwd or '(not recorded)'} is gone")
    return plan(CONFIRM if unchecked else RUN, argv, cwd, confirm=unchecked)
