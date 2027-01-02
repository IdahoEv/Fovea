"""Join session records to live herdr terminals on the host that owns both (B9).

Core-local terminal IDs and PIDs mean nothing elsewhere, so a join is decided only where the records are.
A working directory alone never joins. A thread ID in a Codex title overrides every other claim."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from fovea.contracts import TerminalFacts

ACTIVITY = {"working": "working", "blocked": "waiting", "done": "idle", "idle": "idle"}
STOPPED = ("not_running", "removed")
# Recorded times have one-second resolution.
SLACK = timedelta(seconds=1)
# Codex's `thread-id` title item: a whole ID, or one cut to 29 characters and an ellipsis.
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]"
TITLE_THREAD = re.compile(rf"(?<![0-9a-f-])(?:{_UUID}{{12}}(?![0-9a-f-])|{_UUID}{{3,11}}(?=\.\.\.|…))")


@dataclass(frozen=True)
class Evidence:
    """Same-host facts about a session's process."""

    pids: frozenset[int] = frozenset()
    job_id: str = ""
    # A background worker inherits its environment from whatever terminal warmed it.
    background: bool = False
    # A shared server process holds the session, so no one terminal's environment or PID is its own.
    shared: bool = False
    # Processes of other sessions whose terminal shows this one.
    viewers: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Join:
    session_id: str
    terminal: str = ""
    via: str = ""
    status: str = ""
    status_at: str = ""
    ambiguous: str = ""
    job: str = ""
    # The recorded terminal, once it is no longer live.
    gone: str = ""

    def to_dict(self) -> dict[str, str]:
        return {k: v for k, v in asdict(self).items() if v}


Step = Callable[[Mapping[str, Any], Evidence, TerminalFacts], bool]


def _time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _started_before(terminal: TerminalFacts, moment: Any) -> bool:
    """Whether the terminal's process is old enough to be the one seen at `moment`, not a later reuse."""
    started, seen = _time(terminal.started_at), _time(moment)
    return started is not None and seen is not None and started <= seen + SLACK


def _titled(terminal: TerminalFacts) -> str:
    """The thread a Codex terminal says it shows now, as a prefix of its ID; "" when it doesn't say."""
    found = TITLE_THREAD.search(terminal.title) if terminal.tool == "codex" else None
    return found.group() if found else ""


def _shows_another(session: Mapping[str, Any], terminal: TerminalFacts) -> bool:
    shown = _titled(terminal)
    return bool(shown) and not str(session.get("native_id", "")).startswith(shown)


def _runs(session: Mapping[str, Any], evidence: Evidence, terminal: TerminalFacts) -> bool:
    if terminal.tool != session.get("tool") or evidence.background or _shows_another(session, terminal):
        return False
    return not evidence.pids or terminal.pid in evidence.pids


def _moved_on(session: Mapping[str, Any], terminal: TerminalFacts, others: Mapping[str, str]) -> bool:
    """The same program has switched to another open session, so earlier claims on the terminal are stale."""
    native = str(session.get("native_id", ""))
    return native not in terminal.children and any(
        child != native and others.get(child) == session.get("tool") for child in terminal.children
    )


def _captured(core_id: str, others: Mapping[str, str]) -> Step:
    def step(session: Mapping[str, Any], evidence: Evidence, terminal: TerminalFacts) -> bool:
        herdr = session.get("herdr")
        if not core_id or not isinstance(herdr, Mapping) or evidence.shared:
            return False
        if herdr.get("core_id") != core_id or herdr.get("terminal") != terminal.terminal:
            return False
        if not _runs(session, evidence, terminal) or _moved_on(session, terminal, others):
            return False
        return terminal.pid in evidence.pids or _started_before(terminal, herdr.get("captured_at"))

    return step


def _labelled(others: Mapping[str, str]) -> Step:
    """Labels outlive the program they were written for, so each is checked against what runs there now."""
    def step(session: Mapping[str, Any], evidence: Evidence, terminal: TerminalFacts) -> bool:
        if not _runs(session, evidence, terminal) or _moved_on(session, terminal, others):
            return False
        labels = terminal.labels
        if labels.get("fovea_session") == session.get("id") and labels.get("fovea_pid") == str(terminal.pid):
            return True
        launch = session.get("launch_id")
        return bool(launch) and labels.get("fovea_launch") == launch and _started_before(terminal, session.get("started_at"))

    return step


def _has_codex_resume(argv: Sequence[str], native: str) -> bool:
    args = tuple(argv[1:])
    return any(args[i : i + 2] == ("resume", native) for i in range(len(args) - 1))


def _process(others: Mapping[str, str]) -> Step:
    def step(session: Mapping[str, Any], evidence: Evidence, terminal: TerminalFacts) -> bool:
        if terminal.tool != session.get("tool") or _shows_another(session, terminal):
            return False
        if _titled(terminal):
            return True
        if evidence.job_id and tuple(terminal.argv[1:]) == ("attach", evidence.job_id):
            return True
        if terminal.pid in evidence.viewers:
            return True
        native = str(session.get("native_id", ""))
        if native in terminal.children:
            return True
        if terminal.tool == "opencode" and tuple(terminal.argv[1:]) == ("--session", native):
            return not _moved_on(session, terminal, others)
        if terminal.tool == "codex" and _has_codex_resume(terminal.argv, native):
            return not _moved_on(session, terminal, others)
        return not evidence.background and not evidence.shared and terminal.pid in evidence.pids

    return step


def _bled(session: Mapping[str, Any], terminals: Sequence[TerminalFacts]) -> bool:
    """A shared server reports one session's child record from every terminal connected to it."""
    native = str(session.get("native_id", ""))
    return sum(1 for t in terminals if t.tool == session.get("tool") and native in t.children) > 1


def _drop_superseded(claims: dict[str, list[str]], sessions: Mapping[str, Mapping[str, Any]]) -> None:
    """One program can hold several conversations in turn; only the latest capture of a terminal is current."""
    at = {sid: str(sessions[sid].get("herdr", {}).get("captured_at", "")) for sid in claims}
    latest: dict[str, str] = {}
    for sid, matches in claims.items():
        latest[matches[0]] = max(at[sid], latest.get(matches[0], ""))
    for sid in [sid for sid, matches in claims.items() if at[sid] < latest[matches[0]]]:
        del claims[sid]


def _preferred_view(matches: list[str], terminals: Mapping[str, TerminalFacts], facts: Evidence) -> list[str]:
    """`claude attach` tabs and parked sessions' terminals show one job, so when nothing else matches the
    newest can be focused. Other duplicates stay: they may be separate copies of the conversation."""
    attach = ("attach", facts.job_id)
    views = [
        a for a in matches
        if terminals[a].pid in facts.viewers or (facts.job_id and tuple(terminals[a].argv[1:]) == attach)
    ]
    if len(views) != len(matches):
        return matches
    return [max(views, key=lambda a: (terminals[a].started_at, a))]


def _joined(session: Mapping[str, Any], terminal: TerminalFacts, via: str) -> Join:
    status, at = terminal.children.get(str(session.get("native_id", "")), (terminal.status, terminal.status_at))
    mapped = ACTIVITY.get(status, "")
    return Join(str(session.get("id", "")), terminal.terminal, via, mapped, at if mapped else "")


def join(
    sessions: Sequence[Mapping[str, Any]],
    running: Mapping[str, str],
    terminals: Sequence[TerminalFacts],
    *,
    core_id: str,
    evidence: Mapping[str, Evidence],
) -> list[Join]:
    """One entry per session that joined, or that had evidence too ambiguous to use. Each step decides only
    one-to-one matches, and a contested terminal is withheld from later, weaker steps."""
    free = {t.terminal: t for t in terminals}
    waiting = {
        str(s.get("id", "")): s for s in sessions
        if s.get("state") == "open" and running.get(str(s.get("id", ""))) not in STOPPED
    }
    found: list[Join] = []
    others = {str(s.get("native_id", "")): str(s.get("tool", "")) for s in waiting.values()}
    steps: tuple[tuple[str, Step], ...] = (
        ("captured", _captured(core_id, others)), ("label", _labelled(others)), ("process", _process(others)),
    )
    for via, step in steps:
        claims: dict[str, list[str]] = {}
        for sid, session in list(waiting.items()):
            facts = evidence.get(sid, Evidence())
            matches = [address for address, t in free.items() if step(session, facts, t)]
            if via == "process" and _bled(session, terminals):
                found.append(Join(sid, ambiguous="several terminals report this session"))
                del waiting[sid]
            elif matches:
                claims[sid] = _preferred_view(matches, free, facts)
        if via == "captured":
            _drop_superseded(claims, waiting)
        claimants: dict[str, list[str]] = {}
        for sid, matches in claims.items():
            for address in matches:
                claimants.setdefault(address, []).append(sid)
        for sid, matches in claims.items():
            if len(matches) > 1:
                found.append(Join(sid, ambiguous="several terminals match this session"))
            elif len(claimants[matches[0]]) > 1:
                found.append(Join(sid, ambiguous="several sessions match its terminal"))
            else:
                found.append(_joined(waiting[sid], free[matches[0]], via))
            del waiting[sid]
        for address in claimants:
            del free[address]
    return found


def apply(
    sessions: Sequence[Mapping[str, Any]], running: Mapping[str, str], joins: Sequence[Mapping[str, Any]]
) -> tuple[tuple[dict[str, Any], ...], dict[str, str]]:
    """A verified join proves the session runs, and its live herdr status outranks the recorded activity."""
    verified = {str(j.get("session_id", "")): j for j in joins if j.get("terminal")}
    merged: list[dict[str, Any]] = []
    checks = dict(running)
    for session in sessions:
        sid = str(session.get("id", ""))
        found = verified.get(sid)
        if found is None:
            merged.append(dict(session))
            continue
        checks[sid] = "running"
        status = str(found.get("status", ""))
        live = {"activity": {"value": status, "updated_at": str(found.get("status_at", ""))}} if status else {}
        merged.append({**session, **live})
    return tuple(merged), checks
