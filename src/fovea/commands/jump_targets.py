"""Find the session an ID names, on this host or another, and what a jump to it would do."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.commands import collect, runtime, shadows, snapshot
from fovea.commands import terminals as terminal_join
from fovea.commands.agent_locks import AgentLocks
from fovea.lifecycle import session as session_lc
from fovea.record import paths, query
from fovea.record.query import HostState
from fovea.record.schema import utc_now
from fovea.settings.layers import load_context
from fovea.ui import jump, triage, view


@dataclass(frozen=True)
class Found:
    target: jump.Target
    # None for a workstream that has no session.
    session: Mapping[str, Any] | None = None
    running: str = "unknown"
    machine: str = ""
    stale: str = ""


def _session_of(host: HostState, ident: str) -> dict[str, Any] | None:
    linked = [s for s in host.sessions if s.get("workstream_id") == ident]
    return view.lead_of(linked) or next((dict(s) for s in host.sessions if s.get("id") == ident), None)


def state_check(locks: AgentLocks) -> Callable[[Mapping[str, Any]], str]:
    """Checking every session takes too long for one click or a footer refresh."""
    check = runtime.running_check("", locks)
    return lambda session: snapshot.session_state(check, dict(session))


def _running(session: dict[str, Any], locks: AgentLocks) -> str:
    """An ended record can be running again if it was resumed without Fovea's hooks."""
    if session.get("state") != "ended":
        return state_check(locks)(session)
    live = runtime.running_check("", locks)(session)
    return live if live in (session_lc.RUNNING, session_lc.REMOVED) else "unknown"


def _unstaffed(host: HostState, ident: str, *, machine: str = "", stale: str = "") -> Found | None:
    entry = next((w for w in host.workstreams if w.id == ident), None)
    if entry is None:
        return None
    return Found(jump.unstaffed(entry, machine=machine, stale=stale), machine=machine, stale=stale)


def local(ident: str) -> Found | None:
    recorded = query.load_host()
    named = _session_of(recorded, ident)
    if named is None:
        return _unstaffed(recorded, ident)
    listed = shadows.resolve(recorded, tools=(str(named.get("tool", "")),))
    host = listed.host
    session = _session_of(host, listed.row_of(ident)) or named
    locks = AgentLocks(host.sessions)
    joined = terminal_join.local_join(
        host.sessions, {}, state_check(locks), tools=(str(session.get("tool", "")),), locks=locks
    )
    joins = {j["session_id"]: j for j in joined.to_dicts()}
    shared = False
    if session.get("tool") == "codex":
        live = locks.codex().get(str(session.get("native_id", "")))
        shared = bool(live and live.shared)
    running = _running(session, locks)
    target = jump.resolve(
        session, joins.get(str(session["id"])), resume=snapshot.resume_command, running=running, shared=shared
    )
    return Found(target, session, running)


def configured_hosts(machine: str) -> list[collect.HostConfig]:
    return [h for h in collect.configured_hosts(load_context()) if h.machine == machine]


def collect_machine(machine: str, *, force: bool) -> collect.Report | None:
    """None when no such host is configured."""
    hosts = configured_hosts(machine)
    if not hosts:
        return None
    local_id = JsonlSink(paths.telemetry_dir()).host_id()
    return collect.collect(hosts, now=utc_now(), local_host_id=local_id, force=force)


def _recollect(cached: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """A fresh read of the owning host, or why what is cached can't be acted on."""
    machine = str(cached.get("machine", ""))
    report = collect_machine(machine, force=True)
    if report is None:
        return cached, f"{machine or 'that host'} is not configured"
    if report.failed:
        return cached, f"{machine}: {report.failed[0][1]}"
    fresh = snapshot.cached_host(str(cached.get("host_id", ""))) or cached
    return fresh, f"{machine}'s report is stale" if triage.is_stale(fresh, utc_now()) else ""


def remote(ident: str, cached: dict[str, Any]) -> Found | None:
    found, stale = _recollect(cached)
    machine = str(found.get("machine", ""))
    host, states = triage.host_state(found)
    session = _session_of(host, ident)
    if session is None:
        return _unstaffed(host, ident, machine=machine, stale=stale)
    sid = str(session["id"])
    joins = {str(j.get("session_id", "")): j for j in found.get("joins", [])}
    running = states.get(sid, "unknown")
    target = jump.resolve(
        session, joins.get(sid), resume=snapshot.resume_command, running=running, machine=machine, stale=stale,
    )
    return Found(target, session, running, machine, stale)


def find(ident: str, host: str = "") -> Found | str:
    """A string says why there is nothing to act on."""
    if host and not snapshot.is_local_host(host):
        cached = snapshot.cached_host(host)
        if cached is None:
            return f"no host {host} has reported"
        found = remote(ident, cached)
    else:
        found = local(ident)
    return found or f"no session {ident}"
