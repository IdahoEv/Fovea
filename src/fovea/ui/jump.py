"""Where Enter on an entry goes: its verified live terminal, else how to reach it by hand."""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from fovea.record.query import WorkstreamEntry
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
    # Where `argv` runs when that is another host.
    machine: str = ""
    # Non-empty when nothing shows the session but `fovea resume` can start it.
    resumable: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def _ended(session: Mapping[str, Any], running: str) -> bool:
    # A live check outranks the record: a session resumed without Fovea's hooks still reads as ended.
    return running != "running" and (session.get("state") == "ended" or running in STOPPED)


def _no_terminal_reason(
    session: Mapping[str, Any], found: Mapping[str, Any], *, running: str, shared: bool
) -> str:
    ambiguous = str(found.get("ambiguous", ""))
    if ambiguous:
        return ambiguous
    if _ended(session, running):
        return "this session has ended"
    if found.get("gone"):
        return "its terminal is gone"
    if session.get("tool") == "codex":
        if shared:
            return "no verified herdr terminal (Codex runs in shared daemon mode; run `fovea install`, or add thread-id to tui.terminal_title by hand, then restart Codex to link a terminal)"
        if not isinstance(session.get("herdr"), Mapping):
            return "no herdr terminal recorded for this Codex session (started outside herdr, for example in an editor)"
    if running == "running" and not isinstance(session.get("herdr"), Mapping):
        return "it runs outside herdr"
    return "no verified herdr terminal"


def unstaffed(entry: WorkstreamEntry, *, machine: str = "", stale: str = "") -> Target:
    """A workstream with no session to jump to."""
    if stale:
        return Target(entry.id, reason=stale)
    reason, command = _unstaffed_state(entry)
    return Target(entry.id, reason=reason, command=_on(machine, command))


def _unstaffed_state(entry: WorkstreamEntry) -> tuple[str, str]:
    """Why nothing is working there, and the command that fits the workstream's state."""
    folder = shlex.quote(entry.path)
    if entry.cleanup:
        # A checkout another workstream took over is reachable only through its base.
        if entry.path.endswith(f".replaced-{entry.id}"):
            base, branch = (shlex.quote(str(entry.cleanup.get(k, ""))) for k in ("base_worktree", "branch"))
            folder = f"{base} --branch {branch}"
        return "this workstream is finished and waiting for cleanup", f"fovea finish --dir {folder}"
    if entry.status == "gone":
        return "this workstream's worktree is missing", f"fovea drop {shlex.quote(entry.id)}"
    if entry.status == "unreadable":
        return f"this workstream's record is unreadable: {entry.reason}", ""
    return "this workstream has no agent", f"fovea takeover --dir {folder}" if entry.path else ""


def _on(machine: str, command: str) -> str:
    return f"on {machine}: {command}" if command and machine else command


def resolve(
    session: Mapping[str, Any],
    join: Mapping[str, Any] | None,
    *,
    resume: ResumeCommand,
    running: str = "unknown",
    machine: str = "",
    stale: str = "",
    shared: bool = False,
) -> Target:
    """`machine` names another host; `stale` says why its report can't be trusted now."""
    sid = str(session.get("id", ""))
    found = join or {}
    terminal = str(found.get("terminal", ""))
    if terminal and not stale:
        return Target(sid, f"{machine}/{terminal}" if machine else terminal)
    reason = stale or _no_terminal_reason(session, found, running=running, shared=shared)
    job = str(found.get("job", ""))
    cwd = str(session.get("cwd", ""))
    if job:
        command, warning = f"claude attach {shlex.quote(job)}", ""
    else:
        # Resuming a removed ID would create the session again.
        command = "" if running == "removed" else resume(str(session.get("tool", "")), str(session.get("native_id", "")))
        warning = SECOND_COPY if command and (stale or not _ended(session, running)) else ""
        # Agents find a session to resume from the folder it ran in.
        if command and cwd:
            command = f"cd {shlex.quote(cwd)} && {command}"
    command = _on(machine, command)
    argv: tuple[str, ...] = ()
    if not (stale or found.get("ambiguous")):
        argv = _view_of(session, job, running)
    folder = ""
    if argv and machine:
        argv = _in_folder(cwd, argv)
    elif argv and Path(cwd).is_dir():
        folder = cwd
    return Target(
        sid, reason=reason, command=command, warning=warning, argv=argv, folder=folder,
        machine=machine if argv else "",
    )


def _in_folder(folder: str, argv: tuple[str, ...]) -> tuple[str, ...]:
    """For another host, whose folders can't be checked from here: herdr fails a tab given a removed one."""
    if not (folder and argv):
        return argv
    return ("sh", "-c", 'cd -- "$1" 2>/dev/null; shift; exec "$@"', "sh", folder, *argv)


def _view_of(session: Mapping[str, Any], job: str, running: str) -> tuple[str, ...]:
    if job:
        return ("claude", "attach", job)
    native = str(session.get("native_id", ""))
    # OpenCode's server holds the session; `--session` with a removed ID would create it again.
    if session.get("tool") == "opencode" and native and running != "removed":
        return ("opencode", "--session", native)
    return ()
