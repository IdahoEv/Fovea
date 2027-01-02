"""Find what `fovea show` was asked about before anything live is probed, so only that is."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from fovea.commands import discovery, targets
from fovea.commands.settings_resolver import SettingsResolver
from fovea.record import paths
from fovea.record.query import HostState, WorkstreamEntry
from fovea.ui import view


@dataclass(frozen=True)
class Scope:
    host: HostState
    worktree: dict[str, Any] | None = None  # the unrecorded worktree to show, when that is the target


def unlinked_worktree(
    host: HostState, ident: str, directory: str, resolver: SettingsResolver
) -> dict[str, Any] | None:
    """The unrecorded worktree named `ident` (branch or folder), or else the one `directory` is in."""
    found = discovery.unlinked_worktrees(host, default_branch=resolver.default_branch)
    if ident:
        matches = [w for w in found if ident in (w["branch"], Path(w["path"]).name, w["path"])]
        if len(matches) > 1:
            raise ValueError(f"{ident} matches several worktrees: " + ", ".join(w["path"] for w in matches))
    else:
        here = paths.find_worktree_root(Path(directory).resolve())
        matches = [w for w in found if here and Path(w["path"]).resolve() == here.resolve()]
    return matches[0] if matches else None


def find(args: argparse.Namespace, host: HostState, resolver: SettingsResolver) -> Scope:
    """The whole host when only a search can tell what `args` names."""
    if not args.id:
        return _here(args, host, resolver)
    target = targets.by_id(args.id, host)
    if target is None:
        return Scope(host)
    kind, found = target
    entry = found if kind == "workstream" else targets.workstream_of(host, found)
    if entry is None:
        return Scope(replace(host, sessions=(found,), workstreams=()))
    return _workstream(host, entry)


def _here(args: argparse.Namespace, host: HostState, resolver: SettingsResolver) -> Scope:
    entry = targets.at_directory(args.dir, host)
    if entry is not None:
        return _workstream(host, entry)
    # An unrecorded folder outranks the calling agent; an explicit --session still names a session.
    worktree = None if args.session else unlinked_worktree(host, "", args.dir, resolver)
    if worktree is None:
        return Scope(host)
    here = view.open_sessions_in(str(worktree["path"]), view.unlinked_sessions(host), {})
    return Scope(replace(host, sessions=tuple(dict(s) for s in here), workstreams=()), worktree)


def _workstream(host: HostState, entry: WorkstreamEntry) -> Scope:
    return Scope(replace(host, sessions=tuple(targets.linked_sessions(host, entry.id)), workstreams=(entry,)))
