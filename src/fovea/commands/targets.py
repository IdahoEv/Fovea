"""Resolve a command's `<id>` argument to a workstream or session on this host."""

from __future__ import annotations

import argparse
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fovea.commands import runtime
from fovea.commands.agent_locks import AgentLocks
from fovea.commands.settings_resolver import SettingsResolver
from fovea.record import paths, query
from fovea.record.query import HostState, WorkstreamEntry
from fovea.settings.layers import SettingsContext
from fovea.ui import row_names
from fovea.ui import tags as tag_rules

WORKSTREAM_ID_RE = re.compile(r"^ws-[0-9a-f]{12}$")
TICKET_RE = re.compile(r"^(?:(?P<prefix>Is|sc-?|#)|(?P<provider>[a-z-]+)#)?(?P<id>[0-9]+)$")


def _ticket_matches(entry: WorkstreamEntry, ident: str) -> bool:
    m = TICKET_RE.match(ident)
    if m is None or entry.status != "ok" or entry.record is None:
        return False
    provider = {"Is": "github", "sc-": "shortcut", "sc": "shortcut", "#": ""}.get(m.group("prefix") or "", "") or (m.group("provider") or "")
    return any(
        str(t.get("id")) == m.group("id") and (not provider or t.get("provider") == provider)
        for t in entry.record.get("tickets", [])
        if isinstance(t, dict)
    )


def _key_matches(entry: WorkstreamEntry, ident: str, settings: SettingsContext | None) -> bool:
    if entry.status != "ok" or entry.record is None:
        return False
    key = row_names.workstream_key(entry.record, settings)
    return bool(key) and key == ident


def workstream_of(host: HostState, session: dict[str, Any]) -> WorkstreamEntry | None:
    ws_id = session.get("workstream_id")
    return next((w for w in host.workstreams if ws_id and w.id == ws_id), None)


def linked_sessions(host: HostState, workstream_id: str) -> list[dict[str, Any]]:
    return [s for s in host.sessions if s.get("workstream_id") == workstream_id]


def by_id(ident: str, host: HostState) -> tuple[str, Any] | None:
    """The workstream or session whose own ID is `ident`."""
    if WORKSTREAM_ID_RE.match(ident):
        entry = next((w for w in host.workstreams if w.id == ident), None)
        return ("workstream", entry) if entry else None
    session = next((s for s in host.sessions if s.get("id") == ident), None)
    return ("session", session) if session is not None else None


def at_directory(directory: str, host: HostState) -> WorkstreamEntry | None:
    worktree = paths.find_worktree_root(Path(directory).resolve())
    if worktree is None:
        return None
    here = str(worktree.resolve())
    return next((w for w in host.workstreams if str(Path(w.path).resolve()) == here), None)


def resolve(
    ident: str, host: HostState, settings: Mapping[str, SettingsContext], args: argparse.Namespace,
    locks: AgentLocks | None = None,
) -> tuple[str, Any] | None:
    """("workstream", entry) or ("session", record); an empty `ident` means where the caller is."""
    found = by_id(ident, host)
    if found is not None or WORKSTREAM_ID_RE.match(ident):
        return found
    if ident:
        matches = [
            w for w in host.workstreams
            if _ticket_matches(w, ident) or _key_matches(w, ident, settings.get(w.id))
        ]
        if len(matches) == 1:
            return "workstream", matches[0]
        if len(matches) > 1:
            raise ValueError(f"{ident} matches several workstreams: " + ", ".join(w.id for w in matches))
        return None
    entry = at_directory(args.dir, host)
    if entry is not None:
        return "workstream", entry
    worktree = paths.find_worktree_root(Path(args.dir).resolve())
    if worktree is not None:
        here = str(worktree.resolve())
        try:
            read = query.read_workstream(worktree)
        except query.UnreadableRecord as exc:
            raise ValueError(f"unreadable workstream record in {here}: {exc.reason}") from exc
        if read is not None:
            unindexed = WorkstreamEntry(read.record.get("id", "") or "(unconverted)", here, "ok", read.record)
            return "workstream", unindexed
    if args.session or runtime.calling_tool(args):
        env = runtime.lifecycle_env(args.dir)
        record = runtime.resolve_session(args, env, locks).record
        return "session", record
    return None


def workstream_settings(entry: WorkstreamEntry, resolver: SettingsResolver) -> SettingsContext:
    """Only an open PR can be ready to merge, so only then must the base branch's requirements be read."""
    return resolver.settings_for(entry.path, include_base=tag_rules.open_pr(entry.record or {}) is not None)


def settings_by_workstream(host: HostState, resolver: SettingsResolver | None = None) -> dict[str, SettingsContext]:
    resolver = resolver or SettingsResolver()
    return {w.id: workstream_settings(w, resolver) for w in host.workstreams if w.status == "ok"}
