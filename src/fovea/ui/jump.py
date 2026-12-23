"""Where Enter on an entry goes: its verified live terminal, else how to reach it by hand."""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from fovea.ui.view import STOPPED, ResumeCommand

SECOND_COPY = "it is running or can't be checked, so resuming may open a second copy"


@dataclass(frozen=True)
class Target:
    session_id: str
    terminal: str = ""
    reason: str = ""
    command: str = ""
    warning: str = ""
    # A new terminal that shows the running session without starting a second copy.
    argv: tuple[str, ...] = ()
    folder: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def resolve(
    session: Mapping[str, Any],
    join: Mapping[str, Any] | None,
    *,
    resume: ResumeCommand,
    running: str = "unknown",
    machine: str = "",
    stale: str = "",
) -> Target:
    """`machine` names another host; `stale` says why its report can't be trusted now."""
    sid = str(session.get("id", ""))
    found = join or {}
    terminal = str(found.get("terminal", ""))
    if terminal and not stale:
        return Target(sid, f"{machine}/{terminal}" if machine else terminal)
    reason = stale or str(found.get("ambiguous", "")) or "no verified herdr terminal"
    job = str(found.get("job", ""))
    cwd = str(session.get("cwd", ""))
    if job:
        command, warning = f"claude attach {shlex.quote(job)}", ""
    else:
        command = resume(str(session.get("tool", "")), str(session.get("native_id", "")))
        ended = session.get("state") == "ended" or running in STOPPED
        warning = SECOND_COPY if command and (stale or not ended) else ""
        # Agents find a session to resume from the folder it ran in.
        if command and cwd:
            command = f"cd {shlex.quote(cwd)} && {command}"
    if command and machine:
        command = f"on {machine}: {command}"
    argv: tuple[str, ...] = ()
    if not (machine or stale or found.get("ambiguous")):
        argv = _view_of(session, job, running)
    folder = cwd if argv and Path(cwd).is_dir() else ""
    return Target(sid, reason=reason, command=command, warning=warning, argv=argv, folder=folder)


def _view_of(session: Mapping[str, Any], job: str, running: str) -> tuple[str, ...]:
    if job:
        return ("claude", "attach", job)
    native = str(session.get("native_id", ""))
    # OpenCode's server holds the session; `--session` with a removed ID would create it again.
    if session.get("tool") == "opencode" and native and running != "removed":
        return ("opencode", "--session", native)
    return ()
