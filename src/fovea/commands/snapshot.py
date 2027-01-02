"""`fovea list`, `fovea show [<id>]`, and `fovea snapshot --host-json` over this host's records."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

from fovea.adapters.agent import agy, claude, codex, opencode
from fovea.adapters.host import memory as host_memory
from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.adapters.worktree import git
from fovea.commands import (
    auto_sweep,
    blockers,
    collect,
    discovery,
    host_name,
    pr_cache,
    runtime,
    shadows,
    show_scope,
    targets,
)
from fovea.commands import readings as usage_readings
from fovea.commands import terminals as terminal_join
from fovea.commands.agent_locks import AgentLocks
from fovea.commands.settings_resolver import SettingsResolver
from fovea.contracts import AgentSessionFacts, TreeState
from fovea.lifecycle import session as session_lc
from fovea.record import paths, query
from fovea.record.query import HostState, WorkstreamEntry
from fovea.record.schema import utc_now
from fovea.settings.layers import SettingsContext, load_context
from fovea.ui import detail, detail_table, join, panel, screens, templates, triage, view
from fovea.ui import hidden as ui_hidden
from fovea.ui import snapshot as ui_snapshot

SESSION_ID_RE = re.compile(r"^(?:claude|opencode|codex|agy)-[A-Za-z0-9_-][A-Za-z0-9_.-]*$")


@dataclass(frozen=True)
class Gathered:
    host: HostState
    running: dict[str, str]
    settings: dict[str, SettingsContext]
    now: str
    resolver: SettingsResolver
    locks: AgentLocks
    check: session_lc.RunningCheck
    memory: dict[str, str] = field(default_factory=dict)


SESSION_KINDS = ("standalone", "helper")


def _memory_facts(data: Gathered) -> list[AgentSessionFacts]:
    facts: list[AgentSessionFacts] = []
    for session in data.host.sessions:
        tool = str(session.get("tool", ""))
        native_id = str(session.get("native_id", ""))
        if not tool or not native_id:
            continue
        raw_proc = session.get("process")
        proc: Mapping[str, Any] = raw_proc if isinstance(raw_proc, dict) else {}
        raw_pid = proc.get("pid")
        pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) else None
        sid = str(session.get("id", ""))
        state = str(data.running.get(sid, "unknown"))
        if session.get("state") == "ended":
            state = "not_running"
        facts.append(
            AgentSessionFacts(
                tool=tool,
                native_id=native_id,
                cwd=str(session.get("cwd", "")),
                repo=str(session.get("repo", "")),
                transcript_path=str(session.get("transcript_path", "")),
                pid=pid,
                process_started_at=str(proc.get("started_at", "")),
                running_state=state,
            )
        )
    return facts


def _memory_values(data: Gathered) -> dict[str, str]:
    """One per-session memory sample for the whole command; a failed sample degrades every session to NA."""
    facts = _memory_facts(data)
    ids = [str(session.get("id", "")) for session in data.host.sessions if session.get("id")]
    if not any(fact.pid is not None for fact in facts):
        return {sid: "NA" for sid in ids}
    try:
        sample = host_memory.sample_memory(facts, sessions_only=True)
        return {sid: host_memory.session_memory(sample, sid) for sid in ids}
    except Exception:
        return {sid: "NA" for sid in ids}


def _attach_memory_detail(found: dict[str, Any], memory: Mapping[str, str]) -> None:
    kind = str(found.get("kind", ""))
    sid = str(found.get("id", "") or "")
    found["memory"] = memory.get(sid, "NA") if kind in ("session", *SESSION_KINDS) and sid else "NA"
    sessions = found.get("sessions")
    if isinstance(sessions, list):
        for session in sessions:
            if isinstance(session, dict):
                _attach_memory_detail(session, memory)
    workstream = found.get("workstream")
    if isinstance(workstream, dict):
        _attach_memory_detail(workstream, memory)


def _attach_list_memory(rows: list[view.Row], memory: Mapping[str, str], local_label: str) -> list[view.Row]:
    out: list[view.Row] = []
    for row in rows:
        if row.host != local_label:
            out.append(row)
            continue
        helpers = tuple(
            replace(helper, memory=memory.get(helper.session_id, "NA"))
            if helper.kind in SESSION_KINDS else helper
            for helper in row.helpers
        )
        if row.kind in SESSION_KINDS:
            out.append(replace(row, memory=memory.get(row.session_id, "NA"), helpers=helpers))
        elif helpers:
            out.append(replace(row, helpers=helpers))
        else:
            out.append(row)
    return out


_AGENTS = {"claude": claude, "opencode": opencode, "agy": agy, "codex": codex}


def resume_argv(tool: str, native_id: str) -> tuple[str, ...]:
    """Empty when there is nothing to resume. An ID that reads as an option is not one."""
    agent = _AGENTS.get(tool)
    if agent is None or not native_id or native_id.startswith("-"):
        return ()
    argv: tuple[str, ...] = agent.resume_argv(native_id)
    return argv


def resume_command(tool: str, native_id: str) -> str:
    # Another host's records reach this, and the result is pasted into a shell.
    agent = _AGENTS.get(tool)
    return agent.resume_command(shlex.quote(native_id)) if agent else ""


def session_state(check: session_lc.RunningCheck, session: dict[str, Any]) -> str:
    return "unknown" if session.get("state") == "ended" or query.newer_schema(session) else check(session)


def _left_behind(host: HostState) -> set[str]:
    return {
        str(s.get("id")) for s in view.unlinked_sessions(host)
        if s.get("tool") == opencode.TOOL and view.is_left_behind(s, host.readings.get(str(s.get("id"))))
    }


def gather(
    caller_session_id: str = "", resolver: SettingsResolver | None = None, *,
    host: HostState | None = None, locks: AgentLocks | None = None, listing: bool = False,
    check: session_lc.RunningCheck | None = None,
) -> Gathered:
    """`listing` leaves out of `running` the sessions that no list shows, because checking them is slow.
    `check` is a previous gather's, so a second gather doesn't ask OpenCode again."""
    resolver = resolver or SettingsResolver()
    host = host or query.load_host()
    if listing:
        host = shadows.current(host)
    locks = locks or AgentLocks(host.sessions)
    skipped = _left_behind(host) if listing else set()
    checked = [s for s in host.sessions if str(s.get("id")) not in skipped]
    live = [s for s in checked if s.get("state") != "ended" and not query.newer_schema(s)]
    check = check or runtime.running_check(caller_session_id, locks, live)
    running = {str(s.get("id")): session_state(check, s) for s in checked}
    settings = targets.settings_by_workstream(host, resolver)
    host = replace(host, readings=usage_readings.with_names(checked, host.readings))
    return Gathered(host, running, settings, utc_now(), resolver, locks, check)


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    lst = subparsers.add_parser(
        "list",
        help="Workstreams, worktrees and sessions across hosts, most urgent first",
        epilog=(
            "Default columns: id, ticket, tags, status, memory, goal, last output. "
            "The id column is accepted by `fovea show` (workstream ID, session ID, or worktree path) "
            "and by `fovea jump` for session and workstream IDs only. `--header` prints a column header "
            "aligned with the rows (blank in the kind-glyph column). `--json` exposes workstream_id and session_id."
        ),
    )
    lst.add_argument("--json", action="store_true")
    lst.add_argument("--header", action="store_true", help="Print a column header row above the list")
    lst.add_argument("--all", action="store_true", help="Expand every helper")
    lst.add_argument("--parked", action="store_true", help="Expand the parked workstreams")
    lst.add_argument("--no-refresh", action="store_true", help="Use cached GitHub PR and host state")
    lst.add_argument("--project", default="", help="Only entries of this owner/repo")
    lst.add_argument("--host", default="", help="Only entries of this host: its name, or how its ID starts")
    lst.add_argument("--group-by", choices=triage.GROUP_KEYS, default="")
    lst.add_argument("--width", type=int, default=None, help="Fit lines to this width (default: the terminal's)")

    show = subparsers.add_parser("show", help="Details of a workstream, session or worktree")
    show.add_argument(
        "id", nargs="?", default="",
        help="ws-<id>, <tool>-<native_id>, ticket ID/key, worktree branch/path (as in fovea list's id column); default: here",
    )
    shape = show.add_mutually_exclusive_group()
    shape.add_argument("--json", action="store_true")
    shape.add_argument("--table", action="store_true", help="The same text as JSON label and value rows")
    runtime.add_session_args(show)
    show.add_argument("--host", default="", help="The entry of this host: its name, or how its ID starts")

    snap = subparsers.add_parser("snapshot", help="Machine-readable host snapshot")
    snap.add_argument("--host-json", action="store_true", required=True)


def _unreadable_session(ident: str) -> dict[str, Any] | None:
    if not SESSION_ID_RE.match(ident):
        return None
    try:
        query.read_session(ident)
    except query.UnreadableRecord as exc:
        return detail.unreadable_session_detail(ident, exc.reason)
    return None


def _tree(path: str, pr_head: str = "") -> TreeState | None:
    return git.tree_state(path, pr_head) if path and Path(path).is_dir() else None


def _pr_entry(entry: WorkstreamEntry) -> dict[str, Any] | None:
    if entry.status != "ok":
        return None
    return pr_cache.entry_for(entry, view.current_pr_number(entry.record or {}))


def _pr_head(entry: WorkstreamEntry, pr_entry: dict[str, Any] | None) -> str:
    """The current PR's head as GitHub last gave it. The record's head isn't used: later pushes don't update it."""
    number = view.current_pr_number(entry.record or {})
    cached = (pr_entry or {}).get("pr")
    if number and pr_entry and pr_entry.get("number") == number and isinstance(cached, dict) and cached.get("head"):
        return str(cached["head"])
    return ""


def _title_header(
    found: dict[str, Any], ctx: SettingsContext | None, tree: TreeState | None, *, now: str, titled: bool,
    warned: set[str] | None = None,
) -> str | None:
    if not titled or ctx is None:
        return None
    rich = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    width = shutil.get_terminal_size().columns if rich else 0

    def render(budget: int | None) -> str:
        row = replace(detail.header_row(found), memory=str(found.get("memory") or "NA"))
        return screens.render_title(
            "rich_title" if rich else "simple_list", row, ctx,
            tree=tree, rich=rich, width=budget, now=now,
        )

    try:
        header = render(width or None)
        glyph = detail.title_glyph(str(found.get("kind", "session")))
        if rich and width and not header.startswith(glyph):
            # `_titled` adds the glyph after rendering; reserve its room so the title stays within the terminal.
            header = render(max(1, width - len(glyph) - 1))
        return header
    except (screens.ScreenTemplateError, templates.TemplateSyntaxError) as exc:
        if warned is None or str(exc) not in warned:
            print(f"warning: {exc}; using the default heading", file=sys.stderr)
            if warned is not None:
                warned.add(str(exc))
        return None


def _entry_settings(entry: WorkstreamEntry, resolver: SettingsResolver) -> SettingsContext | None:
    try:
        return targets.workstream_settings(entry, resolver) if entry.path else None
    except Exception:
        return None


class HostRef(NamedTuple):
    """The host a detail describes: the ID it is matched by and the name people read."""

    host: str
    host_name: str


def _workstream_output(
    entry: WorkstreamEntry, data: Gathered, here: HostRef, shown: str = "", *, titled: bool = True,
    warned: set[str] | None = None,
) -> tuple[dict[str, Any], str]:
    pr_entry = _pr_entry(entry)
    tree = _tree(entry.path, _pr_head(entry, pr_entry))
    ctx = data.settings.get(entry.id) or _entry_settings(entry, data.resolver)
    found = detail.workstream_detail(
        entry, targets.linked_sessions(data.host, entry.id), data.running, ctx, data.now, resume_command,
        pr_entry, tree=tree,
        project=pr_cache.repo_slug_of(entry.path) if entry.path else "", **here._asdict(),
        readings=data.host.readings, settings_fallback=ctx,
    )
    _attach_memory_detail(found, data.memory)
    header = _title_header(found, ctx, tree, now=data.now, titled=titled, warned=warned)
    return found, detail.render_workstream_detail(found, shown=shown, header=header)


def _session_output(
    session: dict[str, Any], data: Gathered, here: HostRef, *, titled: bool = True
) -> tuple[dict[str, Any], str]:
    entry = targets.workstream_of(data.host, session)
    cwd = str(session.get("cwd", ""))
    in_worktree = (entry is not None and bool(entry.path and cwd)
                   and Path(cwd).resolve().is_relative_to(Path(entry.path).resolve()))
    pr_head = _pr_head(entry, _pr_entry(entry)) if entry is not None and in_worktree else ""
    tree = _tree(cwd, pr_head)
    folder = entry.path if entry is not None and entry.path else cwd
    ctx = (data.settings.get(entry.id) if entry is not None else None) or data.resolver.display(folder)
    found = detail.session_detail(
        session, data.running.get(str(session.get("id")), "unknown"), data.now, resume_command,
        tree=tree, **here._asdict(), reading=data.host.readings.get(str(session.get("id", ""))),
        ctx=ctx,
    )
    _attach_memory_detail(found, data.memory)
    warned: set[str] = set()
    header = _title_header(found, ctx, tree, now=data.now, titled=titled, warned=warned)
    text = detail.render_session_detail(found, header=header)
    if entry is not None:
        found["workstream"], ws_text = _workstream_output(
            entry, data, here, str(session.get("id", "")), titled=titled, warned=warned
        )
        slug = found["workstream"]["slug"]
        text += f"\n  workstream: {entry.id} ({slug or 'unknown'}) at {entry.path}\n{ws_text}"
    return found, text


def _worktree_output(
    worktree: dict[str, Any], data: Gathered, here: HostRef, *, titled: bool = True
) -> tuple[dict[str, Any], str]:
    path = str(worktree["path"])
    sessions = view.open_sessions_in(path, view.unlinked_sessions(data.host), data.running)
    tree = _tree(path)
    ctx = data.resolver.display(path)
    found = detail.worktree_detail(
        worktree, sessions, data.running, data.now, resume_command, tree=tree, **here._asdict(),
        readings=data.host.readings, ctx=ctx,
    )
    _attach_memory_detail(found, data.memory)
    header = _title_header(found, ctx, tree, now=data.now, titled=titled)
    return found, detail.render_worktree_detail(found, header=header)


def _output(
    args: argparse.Namespace, data: Gathered, worktree: dict[str, Any] | None
) -> tuple[dict[str, Any], str] | None:
    host_id = JsonlSink(paths.telemetry_dir()).host_id()
    here = HostRef(triage.host_label(host_id), host_name.local_name())
    if worktree:
        return _worktree_output(worktree, data, here, titled=not args.json)
    target = targets.resolve(args.id, data.host, data.settings, args, data.locks)
    if target is not None:
        kind, obj = target
        render = _workstream_output if kind == "workstream" else _session_output
        return render(obj, data, here, titled=not args.json)
    unreadable = _unreadable_session(args.id)
    if unreadable is not None:
        _attach_memory_detail(unreadable, data.memory)
        return unreadable, detail.render_unreadable_session(unreadable)
    worktree = show_scope.unlinked_worktree(data.host, args.id, args.dir, data.resolver) if args.id else None
    return _worktree_output(worktree, data, here, titled=not args.json) if worktree else None


def _shown(args: argparse.Namespace, found: dict[str, Any], text: str) -> str:
    if args.json:
        return json.dumps(found, indent=2)
    return json.dumps(detail_table.table_rows(text)) if args.table else text


def is_local_host(wanted: str) -> bool:
    local_id = JsonlSink(paths.telemetry_dir()).host_id()
    return local_id.startswith(wanted) or wanted == host_name.local_name()


def cached_host(wanted: str) -> dict[str, Any] | None:
    """Another host's last collected snapshot, by its name or how its ID starts."""
    found = [
        s for s in query.list_cache_hosts()
        if str(s.get("host_id", "")).startswith(wanted) or wanted == triage.remote_name(s)
    ]
    return max(found, key=lambda s: str(s.get("read_at", ""))) if found else None


def _remote_show(args: argparse.Namespace, snapshot: dict[str, Any]) -> int:
    """Detail from what the other host last reported: nothing is read from this machine's disk."""
    now = utc_now()
    why = triage.unreadable(snapshot)
    if why:
        return runtime.fail(why)
    host, running = triage.host_state(snapshot)
    stale = triage.is_stale(snapshot, now)
    if stale:
        running = dict.fromkeys(running, "unknown")
    else:
        sessions, running = join.apply(host.sessions, running, snapshot.get("joins", []))
        host = replace(host, sessions=sessions)
    label = triage.remote_name(snapshot)
    owner = HostRef(triage.host_label(str(snapshot.get("host_id", ""))), label)
    session = next((s for s in host.sessions if s.get("id") == args.id), None)
    entry = next((w for w in host.workstreams if w.id == args.id), None)
    worktrees = [w for w in snapshot.get("unlinked_worktrees", []) if isinstance(w, dict)]
    matches = [
        w for w in worktrees
        if args.id and args.id in (
            str(w.get("path", "")), str(w.get("branch", "")), Path(str(w.get("path", ""))).name
        )
    ]
    if len(matches) > 1:
        return runtime.fail(
            f"{args.id} matches several worktrees: "
            + ", ".join(str(w.get("path", "")) for w in matches)
        )
    worktree = matches[0] if matches else None
    if session is not None:
        found = detail.session_detail(
            session, running.get(args.id, "unknown"), now, resume_command, **owner._asdict(),
            reading=host.readings.get(args.id),
        )
        text = detail.render_session_detail(found)
    elif entry is not None:
        found = detail.workstream_detail(
            entry, targets.linked_sessions(host, entry.id), running, None, now, resume_command, None,
            **owner._asdict(), readings=host.readings,
        )
        text = detail.render_workstream_detail(found)
    elif worktree is not None:
        here = view.open_sessions_in(str(worktree.get("path", "")), view.unlinked_sessions(host), running)
        found = detail.worktree_detail(
            worktree, here, running, now, resume_command, **owner._asdict(), readings=host.readings,
        )
        text = detail.render_worktree_detail(found)
    else:
        return runtime.fail(f"host {label} reported no workstream or session {args.id} (nor worktree)")
    read_at = str(snapshot.get("read_at", ""))
    note = f"stale: last read {view.age(read_at, now) or '?'} ago\n" if stale else ""
    print(_shown(args, found, note + text))
    return 0


def _with_terminals(data: Gathered, host: HostState) -> Gathered:
    """`data` with live terminal status. The rest of `host` is read only as rivals for the same terminals."""
    shown = [s for s in data.host.sessions if s.get("state") == "open"]
    if not shown:
        return data
    local = terminal_join.local_join(
        host.sessions, data.running, lambda s: session_state(data.check, dict(s)),
        tools={str(s.get("tool", "")) for s in shown}, about={str(s.get("id", "")) for s in shown}, locks=data.locks,
    )
    sessions, running = join.apply(data.host.sessions, data.running, local.to_dicts())
    return replace(data, host=replace(data.host, sessions=sessions), running=running)


def _as_listed(host: HostState, ident: str) -> HostState:
    """A text detail says what its list row says, unless it names a session the list hides."""
    listed = shadows.current(host)
    hidden = {s.get("id") for s in host.sessions} - {s.get("id") for s in listed.sessions}
    return host if ident in hidden else listed


def _show(args: argparse.Namespace) -> int:
    if args.host and not is_local_host(args.host):
        snapshot = cached_host(args.host)
        return _remote_show(args, snapshot) if snapshot else runtime.fail(f"no host {args.host} has reported")
    host, resolver = query.load_host(), SettingsResolver()
    if not args.json:
        host = _as_listed(host, args.id)
    scope = show_scope.find(args, host, resolver)
    data = gather(args.session or "", resolver, host=scope.host, locks=AgentLocks(host.sessions))
    data = _with_terminals(data, host)
    data = replace(data, memory=_memory_values(data))
    try:
        output = _output(args, data, scope.worktree)
    except (ValueError, session_lc.CallingSessionError) as exc:
        return runtime.fail(str(exc))
    if output is None:
        what = args.id or "this directory"
        return runtime.fail(f"no workstream or session found for {what}")
    found, text = output
    print(_shown(args, found, text))
    return 0


def _projects(host: HostState) -> dict[str, str]:
    return {w.id: pr_cache.repo_slug_of(w.path) for w in host.workstreams if w.status == "ok"}


@dataclass(frozen=True)
class Listing:
    """The Triage List as every Fovea view reads it, with what rendering it needs."""

    rows: list[view.Row]
    data: Gathered
    host_id: str
    default_settings: SettingsContext | None
    hidden: dict[str, dict[str, Any]] = field(default_factory=dict)


def build_listing(*, refresh: bool, sweep: bool = False) -> Listing:
    data = gather(listing=True)
    if sweep:
        try:
            auto_sweep.maybe_trigger(data.resolver)
        except Exception as exc:  # a failed trigger must never break the view
            print(f"warning: session sweep not triggered: {exc}", file=sys.stderr)
    prs = pr_cache.targets(data.host)
    released = refresh and blockers.check(data.host, now=data.now)
    if (refresh and pr_cache.refresh(prs, now=data.now).settled) or released:
        data = gather(resolver=data.resolver, locks=data.locks, listing=True, check=data.check)
    host_id = JsonlSink(paths.telemetry_dir()).host_id()
    hosts = collect.configured_hosts(load_context())
    if refresh:
        collect.collect(hosts, now=data.now, local_host_id=host_id)
    for machine, why in collect.errors(hosts):
        print(f"warning: {machine}: {why}", file=sys.stderr)
    projects = _projects(data.host)
    # A skipped session that claims a terminal is still checked, so it can't take one from a live session.
    local = terminal_join.local_join(
        data.host.sessions, data.running, lambda s: session_state(data.check, dict(s)), locks=data.locks
    )
    terminal_join.write_labels(local)
    snapshot = ui_snapshot.host_snapshot(
        data.host, host_id=host_id, read_at=data.now, running=data.running,
        readings=data.host.readings,
        unlinked_worktrees=discovery.unlinked_worktrees(data.host, default_branch=data.resolver.default_branch), projects=projects,
        herdr_core_id=local.core_id, joins=local.to_dicts(),
    )
    default_settings = data.resolver.display(".")
    rows = triage.build(
        [snapshot, *query.list_cache_hosts()], now=data.now, settings=data.settings, prs=pr_cache.entries(prs),
        projects=projects, local_host=host_id, settings_fallback=default_settings,
        settings_for=data.resolver.display, local_name=host_name.local_name(),
    )
    data = replace(data, memory=_memory_values(data))
    rows = _attach_list_memory(rows, data.memory, triage.host_label(host_id))
    return Listing(rows, data, host_id, default_settings, query.read_hidden())


def _list(args: argparse.Namespace) -> int:
    listing = build_listing(refresh=not args.no_refresh, sweep=not args.no_refresh)
    data, host_id, default_settings = listing.data, listing.host_id, listing.default_settings
    rows = triage.filter_rows(
        ui_hidden.visible_rows(listing.rows, listing.hidden), project=args.project, host=args.host
    )
    if args.json:
        print(json.dumps({"read_at": data.now, "entries": [r.to_dict() for r in rows]}, indent=2))
        return 0
    width = args.width if args.width is not None else (shutil.get_terminal_size().columns if sys.stdout.isatty() else 0)
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    errors: list[str] = []
    text = triage.render_list(
        rows, data.now, show_helpers=args.all, group_by=args.group_by, width=width, color=color,
        settings=data.settings, default_settings=default_settings, template_errors=errors,
        settings_for=data.resolver.display, local_host=host_id, header=args.header,
        show_parked=args.parked,
    )
    for error in errors:
        print(f"warning: {error}; that section uses the default row", file=sys.stderr)
    print(text)
    return 0


def _panel_texts(listing: Listing, screen: str) -> dict[str, str]:
    flat = [panel.named_row(r) for row in listing.rows for r in (row, *row.helpers)]
    texts = triage.row_texts(
        flat, screen, listing.data.settings, listing.default_settings, settings_for=listing.data.resolver.display,
        local_host=listing.host_id, now=listing.data.now,
    )
    return {panel.key_of(r): text for r, text in zip(flat, texts, strict=False)}


def panel_names(listing: Listing) -> dict[str, str]:
    return _panel_texts(listing, "panel_row_name")


def panel_details(listing: Listing) -> dict[str, str]:
    return _panel_texts(listing, "panel_row_detail")


def _snapshot(args: argparse.Namespace) -> int:
    data = gather(host=shadows.current(query.load_host()))
    host_id = JsonlSink(paths.telemetry_dir()).host_id()
    local = terminal_join.local_join(data.host.sessions, data.running, locks=data.locks)
    payload = ui_snapshot.host_snapshot(
        data.host,
        host_id=host_id,
        read_at=data.now,
        running=data.running,
        readings=usage_readings.with_names(data.host.sessions, {
            **data.host.readings,
            **usage_readings.pulled_for(
                # A lost terminal is no sign of use, so it earns none of the shared time budget.
                data.host.sessions, {j["session_id"] for j in local.to_dicts() if j.keys() - {"session_id", "gone"}},
            ),
        }),
        unlinked_worktrees=discovery.unlinked_worktrees(data.host, default_branch=data.resolver.default_branch),
        projects=_projects(data.host),
        herdr_core_id=local.core_id or terminal_join.core_id(),
        joins=local.to_dicts(),
    )
    print(json.dumps(payload, indent=2))
    return 0


def handle(args: argparse.Namespace) -> int:
    if args.command == "list":
        return _list(args)
    if args.command == "show":
        return _show(args)
    return _snapshot(args)
