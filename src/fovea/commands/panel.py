"""`fovea panel`, `header`, `jump` and `footer`: what the herdr views show and where Enter goes."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping
from typing import Any

from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.adapters.ui import herdr
from fovea.adapters.worktree import git
from fovea.commands import collect, placement, readings, runtime, shadows, snapshot
from fovea.commands import terminals as terminal_join
from fovea.commands.agent_locks import AgentLocks
from fovea.commands.settings_resolver import SettingsResolver
from fovea.contracts import TerminalFacts
from fovea.record import paths, query
from fovea.record.query import HostState
from fovea.record.schema import utc_now
from fovea.settings.layers import load_context
from fovea.settings.resolve import resolve_all
from fovea.ui import footer, header, jump, panel, statusline, triage, view


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    pane = subparsers.add_parser("panel", help="The Triage List as JSON for the herdr panel")
    pane.add_argument("--no-refresh", action="store_true", help="Use cached GitHub PR and host state")
    pane.add_argument("--project", default="")
    pane.add_argument("--host", default="", help="Only entries of this host: its name, or how its ID starts")
    pane.add_argument("--group-by", choices=triage.GROUP_KEYS, default="")
    pane.add_argument("--show-hidden", action="store_true", help="Also list hidden rows, marked hidden")

    subparsers.add_parser("header", help="The most urgent alert as JSON for the herdr header")

    go = subparsers.add_parser("jump", help="The live terminal of a session, or how to resume it")
    go.add_argument("id", help="<tool>-<native_id> or ws-<id> (its lead), as in fovea list's id column")
    go.add_argument("--host", default="", help="The host: its name, or how its ID starts")
    go.add_argument("--json", action="store_true")

    foot = subparsers.add_parser("footer", help="The statusline of the agent in a herdr terminal")
    foot.add_argument("--terminal", required=True, help="t3, or machine/t3")


def _panel(args: argparse.Namespace) -> int:
    listing = snapshot.build_listing(refresh=not args.no_refresh, sweep=not args.no_refresh)
    found = panel.model(
        listing.rows, listing.data.now, group_by=args.group_by, project=args.project, host=args.host,
        names=snapshot.panel_names(listing), details=snapshot.panel_details(listing),
        local_host=triage.host_label(listing.host_id), hidden=listing.hidden, show_hidden=args.show_hidden,
    )
    print(json.dumps(found))
    return 0


def _header() -> int:
    listing = snapshot.build_listing(refresh=False)
    found = header.model(
        listing.rows, listing.data.now, names=snapshot.panel_names(listing),
        local_host=triage.host_label(listing.host_id), hidden=listing.hidden,
    )
    print(json.dumps(found))
    return 0


def _session_of(host: HostState, ident: str) -> dict[str, Any] | None:
    linked = [s for s in host.sessions if s.get("workstream_id") == ident]
    return view.lead_of(linked) or next((dict(s) for s in host.sessions if s.get("id") == ident), None)


def _local_target(ident: str) -> jump.Target | None:
    recorded = query.load_host()
    named = _session_of(recorded, ident)
    if named is None:
        return _unstaffed(recorded, ident)
    listed = shadows.resolve(recorded, tools=(str(named.get("tool", "")),))
    host = listed.host
    session = _session_of(host, listed.row_of(ident)) or named
    locks = AgentLocks(host.sessions)
    check = _state_check(locks)
    found = terminal_join.local_join(host.sessions, {}, check, tools=(str(session.get("tool", "")),), locks=locks)
    joins = {j["session_id"]: j for j in found.to_dicts()}
    shared = False
    if session.get("tool") == "codex":
        live = locks.codex().get(str(session.get("native_id", "")))
        shared = bool(live and live.shared)
    return jump.resolve(
        session, joins.get(str(session["id"])), resume=snapshot.resume_command, running=check(session), shared=shared
    )


def _unstaffed(host: HostState, ident: str, *, machine: str = "", stale: str = "") -> jump.Target | None:
    entry = next((w for w in host.workstreams if w.id == ident), None)
    return jump.unstaffed(entry, machine=machine, stale=stale) if entry else None


def _state_check(locks: AgentLocks) -> Callable[[Mapping[str, Any]], str]:
    """Checking every session takes too long for one click or a footer refresh."""
    check = runtime.running_check("", locks)
    return lambda session: snapshot.session_state(check, dict(session))


def _collect(machine: str, *, force: bool) -> collect.Report | None:
    """None when no such host is configured."""
    hosts = [h for h in collect.configured_hosts(load_context()) if h.machine == machine]
    if not hosts:
        return None
    local_id = JsonlSink(paths.telemetry_dir()).host_id()
    return collect.collect(hosts, now=utc_now(), local_host_id=local_id, force=force)


def _recollect(cached: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """A fresh read of the owning host, or why what is cached can't be acted on."""
    machine = str(cached.get("machine", ""))
    report = _collect(machine, force=True)
    if report is None:
        return cached, f"{machine or 'that host'} is not configured"
    if report.failed:
        return cached, f"{machine}: {report.failed[0][1]}"
    fresh = snapshot.cached_host(str(cached.get("host_id", ""))) or cached
    return fresh, f"{machine}'s report is stale" if triage.is_stale(fresh, utc_now()) else ""


def _remote_target(ident: str, cached: dict[str, Any]) -> jump.Target | None:
    found, stale = _recollect(cached)
    host, running = triage.host_state(found)
    session = _session_of(host, ident)
    if session is None:
        return _unstaffed(host, ident, machine=str(found.get("machine", "")), stale=stale)
    sid = str(session["id"])
    joins = {str(j.get("session_id", "")): j for j in found.get("joins", [])}
    return jump.resolve(
        session, joins.get(sid), resume=snapshot.resume_command, running=running.get(sid, "unknown"),
        machine=str(found.get("machine", "")), stale=stale,
    )


def _jump(args: argparse.Namespace) -> int:
    if args.host and not snapshot.is_local_host(args.host):
        cached = snapshot.cached_host(args.host)
        if cached is None:
            return runtime.fail(f"no host {args.host} has reported")
        target = _remote_target(args.id, cached)
    else:
        target = _local_target(args.id)
    if target is None:
        return runtime.fail(f"no session {args.id}")
    if args.json:
        print(json.dumps(target.to_dict()))
    elif target.terminal:
        print(f"hc attach {target.terminal}")
    else:
        print("\n".join(line for line in (target.reason, target.warning, target.command) if line))
    return 0 if args.json or target.terminal else 1


def _footer_settings(resolver: SettingsResolver, session: Mapping[str, Any], *, local: bool) -> tuple[Any, dict[str, Any]]:
    cwd = str(session.get("cwd", ""))
    settings = resolver.settings_for((cwd if local else "") or ".", include_base=False)
    return settings, resolve_all(settings)


def _footer_lines(host: HostState, sid: str, *, local: bool) -> list[list[dict[str, object]]]:
    session = next((dict(s) for s in host.sessions if s.get("id") == sid), None)
    if session is None:
        return []
    tool, cwd = str(session.get("tool", "")), str(session.get("cwd", ""))
    settings, values = _footer_settings(SettingsResolver(calling_tool=tool), session, local=local)
    if not placement.footer_shows(tool, values):
        return []
    worktree = paths.find_worktree_root(cwd) if local and cwd else None
    reading = (readings.pulled(session) if local else None) or host.readings.get(sid, {})
    entry = next((w for w in host.workstreams if w.id == session.get("workstream_id")), None)
    if view.usage_fields(reading, utc_now()).get("quota_stale"):
        reading = {name: value for name, value in reading.items() if name != "quota"}
    facts = statusline.StatusFacts(
        status=readings.from_reading(session, reading, str(session.get("repo", "")).rpartition("/")[2]),
        session=session,
        workstream=entry.record if entry and entry.status == "ok" else None,
        workstream_unreadable=entry is not None and entry.status == "unreadable",
        sync=git.tree_sync(worktree) if worktree is not None else None,
    )
    rendered = statusline.render_statusline(
        statusline.status_values(facts, settings, project_color=str(values.get("project.color", ""))),
        values.get(f"ui.templates.{statusline.SCREEN}"),
    )
    return footer.spans(rendered)


def _could_show(host: HostState, tool: str) -> bool:
    """Agents that draw their own statusline usually want no footer; learning that is cheaper than a join."""
    if tool not in placement.KEYS:
        return True
    resolver = SettingsResolver(calling_tool=tool)
    return any(
        placement.footer_shows(tool, _footer_settings(resolver, s, local=True)[1])
        for s in host.sessions if s.get("tool") == tool
    )


def _blank(host: HostState, sid: str, tool: str, *, local: bool) -> bool:
    session = next((s for s in host.sessions if s.get("id") == sid), {})
    tool = str(session.get("tool", "")) or tool
    if tool not in placement.KEYS:
        return False
    resolver = SettingsResolver(calling_tool=tool)
    return placement.footer_blank(tool, _footer_settings(resolver, session, local=local)[1])


def _facts(terminal: str) -> TerminalFacts | None:
    try:
        return herdr.terminal(terminal)
    except herdr.HerdrError:
        return None


def _local_joins(host: HostState, facts: TerminalFacts | None) -> list[dict[str, str]]:
    """The joins that could name the terminal. Most terminals are shells, which have no footer,
    so the terminal itself is read before anything else."""
    if facts is None or not facts.tool or not _could_show(host, facts.tool):
        return []
    host = shadows.current(host, tools=(facts.tool,))
    locks = AgentLocks(host.sessions)
    return terminal_join.local_join(
        host.sessions, {}, _state_check(locks), tools=(facts.tool,), locks=locks
    ).to_dicts()


def _footer(args: argparse.Namespace) -> int:
    machine, _, terminal = str(args.terminal).rpartition("/")
    facts = None
    if machine:
        # No other view may be open to keep this host's report current.
        _collect(machine, force=False)
        cached = max(
            (s for s in query.list_cache_hosts() if s.get("machine") == machine),
            key=lambda s: str(s.get("read_at", "")), default=None,
        )
        fresh = cached is not None and not triage.is_stale(cached, utc_now())
        host = triage.host_state(cached)[0] if cached is not None and fresh else HostState((), ())
        joins = list(cached.get("joins", [])) if cached is not None and fresh else []
    else:
        host = query.load_host()
        facts = _facts(terminal)
        joins = _local_joins(host, facts)
    sid = next((str(j.get("session_id", "")) for j in joins if j.get("terminal") == terminal), "")
    if not sid and facts is not None:
        sid = terminal_join.viewed_session(host.sessions, facts)
    lines = _footer_lines(host, sid, local=not machine) if sid else []
    blank = not lines and _blank(host, sid, facts.tool if facts else "", local=not machine)
    found: dict[str, object] = {"session_id": sid if lines else "", "lines": lines}
    print(json.dumps({**found, "blank": True} if blank else found))
    return 0


def handle(args: argparse.Namespace) -> int:
    if args.command == "panel":
        return _panel(args)
    if args.command == "header":
        return _header()
    if args.command == "jump":
        return _jump(args)
    return _footer(args)
