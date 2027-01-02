"""Gather this host's terminals and process evidence, and join its sessions to them."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from fovea.adapters.agent import claude
from fovea.adapters.ui import herdr
from fovea.commands.agent_locks import AgentLocks
from fovea.contracts import TerminalFacts
from fovea.ui import join

LABEL_SESSION, LABEL_PID = "fovea_session", "fovea_pid"


@dataclass(frozen=True)
class LocalJoin:
    core_id: str = ""
    joins: tuple[join.Join, ...] = ()
    terminals: tuple[TerminalFacts, ...] = ()

    def to_dicts(self) -> list[dict[str, str]]:
        return [j.to_dict() for j in self.joins]


def _started(pid: int) -> str:
    try:
        moment = datetime.strptime(claude.process_start(pid), "%a %b %d %H:%M:%S %Y")
    except ValueError:
        return ""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _claude_evidence(sessions: Sequence[Mapping[str, Any]], _locks: AgentLocks) -> dict[str, join.Evidence]:
    files = claude.process_files()
    parked = claude.parked_sessions(files)
    found: dict[str, join.Evidence] = {}
    for session in sessions:
        native = str(session.get("native_id", ""))
        mine = claude.session_files(files, native)
        if not mine:
            continue
        found[str(session["id"])] = join.Evidence(
            pids=frozenset(d["pid"] for d in mine),
            job_id=next((d["jobId"] for d in mine if isinstance(d.get("jobId"), str)), ""),
            background=any(d.get("kind") in claude.BACKGROUND_KINDS for d in mine),
            viewers=frozenset(
                d["pid"] for parent, job in parked.items() if job.get("sessionId") == native
                for d in claude.session_files(files, parent)
            ),
        )
    return found


def _codex_evidence(sessions: Sequence[Mapping[str, Any]], locks: AgentLocks) -> dict[str, join.Evidence]:
    live = locks.codex()
    found: dict[str, join.Evidence] = {}
    for session in sessions:
        state = live.get(str(session.get("native_id", "")))
        if state is not None:
            pids = frozenset({state.pid}) if state.pid else frozenset()
            found[str(session["id"])] = join.Evidence(pids=pids, shared=state.shared)
    return found


def _agy_evidence(sessions: Sequence[Mapping[str, Any]], locks: AgentLocks) -> dict[str, join.Evidence]:
    found: dict[str, join.Evidence] = {}
    for session in sessions:
        pids = locks.agy_pids(str(session.get("native_id", "")))
        if pids is not None:
            found[str(session["id"])] = join.Evidence(pids=pids)
    return found


_EVIDENCE = {"claude": _claude_evidence, "codex": _codex_evidence, "agy": _agy_evidence}


def local_join(
    sessions: Sequence[Mapping[str, Any]],
    running: Mapping[str, str],
    check: Callable[[Mapping[str, Any]], str] | None = None,
    *,
    tools: Collection[str] = (),
    about: Collection[str] = (),
    locks: AgentLocks | None = None,
) -> LocalJoin:
    """Nothing when `hc` can't answer: an unjoined session keeps what its own records say. `check` supplies
    running states missing from `running`, only for sessions a terminal could be. With `tools`, other
    agents' sessions and terminals are left out; only same-agent claims can compete, so ambiguity still shows.
    With `about`, only those sessions' joins are returned, and a rival is checked only if it changes them."""
    open_sessions = [s for s in sessions if s.get("state") == "open" and (not tools or s.get("tool") in tools)]
    if not open_sessions:
        return LocalJoin()
    core_id = herdr.local_core_id()
    if not core_id:
        return LocalJoin()
    unread: set[str] = set()
    try:
        terminals = herdr.terminals(unread=unread)
    except herdr.HerdrError:
        return LocalJoin(core_id)
    live = unread | {t.terminal for t in terminals}
    lost = {
        str(s.get("id", "")): address for s in open_sessions
        if (address := _recorded_terminal(s, core_id)) and address not in live
    }
    if tools:
        terminals = [t for t in terminals if t.tool in tools]
    # A background session needs its job ID even with no terminal of its tool open.
    agents = {t.tool for t in terminals} | {"claude"}
    # Evidence tells whether a lost terminal was ever the session's own.
    agents |= {str(s.get("tool", "")) for s in open_sessions if str(s.get("id", "")) in lost}
    open_sessions = [s for s in open_sessions if s.get("tool") in agents]
    locks = locks or AgentLocks(open_sessions)
    evidence: dict[str, join.Evidence] = {}
    for agent, gather in _EVIDENCE.items():
        mine = [s for s in open_sessions if s.get("tool") == agent]
        if mine:
            evidence.update(gather(mine, locks))
    terminals = [replace(t, started_at=_started(t.pid)) if t.tool else t for t in terminals]
    states = dict(running)
    by_id = {str(s.get("id", "")): s for s in open_sessions}

    def joined(without: Collection[str] = ()) -> list[join.Join]:
        mine = [s for sid, s in by_id.items() if sid not in without]
        return join.join(mine, states, terminals, core_id=core_id, evidence=evidence)

    def wanted(joins: Iterable[join.Join]) -> list[join.Join]:
        return [j for j in joins if not about or j.session_id in about]

    while True:
        found = joined()
        unchecked = [j.session_id for j in found if j.session_id not in states]
        if check is None or not unchecked or (about and wanted(found) == wanted(joined(unchecked))):
            break
        # Dropping a stopped claimant can surface another one, so join again.
        states.update({sid: check(by_id[sid]) for sid in unchecked})
    joins = _with_gone(_with_jobs(found, evidence), lost, evidence)
    return LocalJoin(core_id, tuple(wanted(joins)), tuple(terminals))


def _recorded_terminal(session: Mapping[str, Any], core_id: str) -> str:
    at = session.get("herdr")
    return str(at.get("terminal", "")) if isinstance(at, Mapping) and at.get("core_id") == core_id else ""


def _with_gone(
    found: Sequence[join.Join], lost: Mapping[str, str], evidence: Mapping[str, join.Evidence]
) -> tuple[join.Join, ...]:
    joined = {j.session_id: j for j in found}
    for sid, address in lost.items():
        facts = evidence.get(sid, join.Evidence())
        current = joined.get(sid)
        # A background or daemon session records whichever terminal started its server.
        if not (facts.background or facts.shared) and (current is None or not current.terminal):
            joined[sid] = replace(current or join.Join(sid), gone=address)
    return tuple(joined.values())


def _with_jobs(found: list[join.Join], evidence: Mapping[str, join.Evidence]) -> tuple[join.Join, ...]:
    """A background session with no terminal can still be attached by its job ID."""
    joined = {j.session_id: j for j in found}
    for sid, facts in evidence.items():
        current = joined.get(sid)
        if facts.background and facts.job_id and (current is None or not current.terminal):
            joined[sid] = replace(current or join.Join(sid), job=facts.job_id)
    return tuple(joined.values())


def viewed_session(sessions: Sequence[Mapping[str, Any]], facts: TerminalFacts) -> str:
    """The background session a `claude agents` terminal shows. Only its title says which, so this names a
    footer and nothing that acts on the session."""
    if facts.tool != claude.TOOL or facts.argv[1:2] != ("agents",) or not facts.title:
        return ""
    natives = {
        d.get("sessionId") for d in claude.process_files()
        if d.get("name") == facts.title and d.get("kind") in claude.BACKGROUND_KINDS and claude.pid_alive(d["pid"])
    }
    if len(natives) != 1:
        return ""
    return next((
        str(s.get("id", "")) for s in sessions
        if s.get("tool") == claude.TOOL and s.get("state") == "open" and s.get("native_id") in natives
    ), "")


def core_id() -> str:
    return herdr.local_core_id()


def write_labels(local: LocalJoin) -> None:
    """Keep a verified join findable after its stronger evidence is gone. The PID ties the label to the
    program it was verified against, so a later one in the same terminal does not inherit it."""
    by_address = {t.terminal: t for t in local.terminals}
    for found in local.joins:
        terminal = by_address.get(found.terminal)
        if terminal is None or found.via == "label":
            continue
        wanted = {LABEL_SESSION: found.session_id, LABEL_PID: str(terminal.pid)}
        if any(terminal.labels.get(k) != v for k, v in wanted.items()):
            try:
                herdr.label(found.terminal, wanted)
            except herdr.HerdrError:
                return
