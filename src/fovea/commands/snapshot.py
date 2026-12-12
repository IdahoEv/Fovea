"""`fovea list`, `fovea show [<id>]`, and `fovea snapshot --host-json` over this host's records."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fovea.adapters.agent import claude, opencode
from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.commands import discovery, pr_cache, runtime
from fovea.lifecycle import session as session_lc
from fovea.record import paths, query
from fovea.record.query import HostState, WorkstreamEntry
from fovea.record.schema import utc_now
from fovea.settings.layers import SettingsContext
from fovea.ui import snapshot as ui_snapshot
from fovea.ui import triage, view

WORKSTREAM_ID_RE = re.compile(r"^ws-[0-9a-f]{12}$")
TICKET_RE = re.compile(r"^(?:(?P<prefix>Is|sc-|#)|(?P<provider>[a-z-]+)#)?(?P<id>[0-9]+)$")


@dataclass(frozen=True)
class Gathered:
    host: HostState
    running: dict[str, str]
    settings: dict[str, SettingsContext]
    now: str


def resume_command(tool: str, native_id: str) -> str:
    if tool == "claude":
        return claude.resume_command(native_id)
    if tool == "opencode":
        return opencode.resume_command(native_id)
    return ""


def gather(caller_session_id: str = "") -> Gathered:
    host = query.load_host()
    check = runtime.running_check(caller_session_id)
    running = {str(s.get("id")): "unknown" if s.get("state") == "ended" else check(s) for s in host.sessions}
    settings = {w.id: runtime.settings_for(w.path) for w in host.workstreams if w.status == "ok"}
    return Gathered(host, running, settings, utc_now())


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    lst = subparsers.add_parser("list", help="Workstreams, worktrees and sessions across hosts, most urgent first")
    lst.add_argument("--json", action="store_true")
    lst.add_argument("--all", action="store_true", help="Expand every helper")
    lst.add_argument("--no-refresh", action="store_true", help="Use cached GitHub PR state without reading GitHub")
    lst.add_argument("--project", default="", help="Only entries of this owner/repo")
    lst.add_argument("--host", default="", help="Only entries of the host whose ID starts with this")
    lst.add_argument("--group-by", choices=triage.GROUP_KEYS, default="")
    lst.add_argument("--width", type=int, default=None, help="Fit lines to this width (default: the terminal's)")

    show = subparsers.add_parser("show", help="Details of a workstream or session")
    show.add_argument("id", nargs="?", default="", help="ws-<id>, <tool>-<native_id>, ticket ID/key; default: here")
    show.add_argument("--json", action="store_true")
    runtime.add_session_args(show)

    snap = subparsers.add_parser("snapshot", help="Machine-readable host snapshot")
    snap.add_argument("--host-json", action="store_true", required=True)


def _linked(host: HostState, workstream_id: str) -> list[dict[str, Any]]:
    return [s for s in host.sessions if s.get("workstream_id") == workstream_id]


def _ticket_matches(entry: WorkstreamEntry, ident: str) -> bool:
    m = TICKET_RE.match(ident)
    if m is None or entry.record is None:
        return False
    provider = {"Is": "github", "sc-": "shortcut", "#": ""}.get(m.group("prefix") or "", "") or (m.group("provider") or "")
    return any(
        str(t.get("id")) == m.group("id") and (not provider or t.get("provider") == provider)
        for t in entry.record.get("tickets", [])
        if isinstance(t, dict)
    )


def _key_matches(entry: WorkstreamEntry, ident: str, settings: SettingsContext | None) -> bool:
    if entry.record is None:
        return False
    key = view.workstream_key(entry.record, settings)
    return bool(key) and key == ident


def _resolve_target(ident: str, data: Gathered, args: argparse.Namespace) -> tuple[str, Any] | None:
    host = data.host
    if WORKSTREAM_ID_RE.match(ident):
        entry = next((w for w in host.workstreams if w.id == ident), None)
        return ("workstream", entry) if entry else None
    session = next((s for s in host.sessions if s.get("id") == ident), None)
    if session is not None:
        return "session", session
    if ident:
        matches = [
            w for w in host.workstreams
            if _ticket_matches(w, ident) or _key_matches(w, ident, data.settings.get(w.id))
        ]
        if len(matches) == 1:
            return "workstream", matches[0]
        if len(matches) > 1:
            raise ValueError(f"{ident} matches several workstreams: " + ", ".join(w.id for w in matches))
        return None
    worktree = paths.find_worktree_root(Path(args.dir).resolve())
    if worktree is not None:
        here = str(worktree.resolve())
        entry = next((w for w in host.workstreams if str(Path(w.path).resolve()) == here), None)
        if entry is not None:
            return "workstream", entry
        try:
            read = query.read_workstream(worktree)
        except query.UnreadableRecord as exc:
            raise ValueError(f"unreadable workstream record in {here}: {exc.reason}") from exc
        if read is not None:
            unindexed = WorkstreamEntry(read.record.get("id", "") or "(unconverted)", here, "ok", read.record)
            return "workstream", unindexed
    if args.session or runtime.calling_tool(args):
        env = runtime.lifecycle_env(args.dir)
        record = runtime.resolve_session(args, env).record
        return "session", record
    return None


def _show(args: argparse.Namespace) -> int:
    caller = args.session or ""
    data = gather(caller)
    try:
        target = _resolve_target(args.id, data, args)
    except (ValueError, session_lc.CallingSessionError) as exc:
        return runtime.fail(str(exc))
    if target is None:
        what = args.id or "this directory"
        return runtime.fail(f"no workstream or session found for {what}")
    kind, obj = target
    if kind == "workstream":
        pr_entry = pr_cache.entries(pr_cache.targets(HostState(sessions=(), workstreams=(obj,)))).get(obj.id)
        detail = view.workstream_detail(
            obj, _linked(data.host, obj.id), data.running, data.settings.get(obj.id), data.now, resume_command,
            pr_entry,
        )
        print(json.dumps(detail, indent=2) if args.json else view.render_workstream_detail(detail))
        return 0
    detail = view.session_detail(obj, data.running.get(str(obj.get("id")), "unknown"), data.now, resume_command)
    ws_id = str(obj.get("workstream_id", ""))
    entry = next((w for w in data.host.workstreams if w.id == ws_id), None)
    if entry is not None:
        detail["workstream"] = {"id": entry.id, "path": entry.path, "slug": (entry.record or {}).get("slug", "")}
    if args.json:
        print(json.dumps(detail, indent=2))
    else:
        print(view.render_session_detail(detail))
        if entry is not None:
            print(f"  workstream: {entry.id} ({detail['workstream']['slug']}) at {entry.path}")
    return 0


def _projects(host: HostState) -> dict[str, str]:
    return {w.id: pr_cache.repo_slug_of(w.path) for w in host.workstreams if w.status == "ok"}


def _list(args: argparse.Namespace) -> int:
    data = gather()
    prs = pr_cache.targets(data.host)
    if not args.no_refresh and pr_cache.refresh(prs, now=data.now).settled:
        data = gather()
    host_id = JsonlSink(paths.telemetry_dir()).host_id()
    projects = _projects(data.host)
    snapshot = ui_snapshot.host_snapshot(
        data.host, host_id=host_id, read_at=data.now, running=data.running,
        unlinked_worktrees=discovery.unlinked_worktrees(data.host), projects=projects,
    )
    rows = triage.build(
        [snapshot, *query.list_cache_hosts()], now=data.now, settings=data.settings, prs=pr_cache.entries(prs),
        projects=projects, local_host=host_id,
    )
    rows = triage.filter_rows(rows, project=args.project, host=args.host)
    if args.json:
        print(json.dumps({"read_at": data.now, "entries": [r.to_dict() for r in rows]}, indent=2))
        return 0
    width = args.width if args.width is not None else (shutil.get_terminal_size().columns if sys.stdout.isatty() else 0)
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    print(triage.render_list(rows, data.now, show_helpers=args.all, group_by=args.group_by, width=width, color=color))
    return 0


def _snapshot(args: argparse.Namespace) -> int:
    data = gather()
    host_id = JsonlSink(paths.telemetry_dir()).host_id()
    payload = ui_snapshot.host_snapshot(
        data.host,
        host_id=host_id,
        read_at=data.now,
        running=data.running,
        readings=query.list_readings(),
        unlinked_worktrees=discovery.unlinked_worktrees(data.host),
        projects=_projects(data.host),
    )
    print(json.dumps(payload, indent=2))
    return 0


def handle(args: argparse.Namespace) -> int:
    if args.command == "list":
        return _list(args)
    if args.command == "show":
        return _show(args)
    return _snapshot(args)
