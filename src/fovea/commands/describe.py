"""`fovea rename` and `fovea summary`: how a workstream or session is described in the list."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fovea.commands import runtime, targets
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.record import query
from fovea.record.query import HostState, WorkstreamEntry
from fovea.record.schema import RecordError

ID_HELP = "ws-<id>, <tool>-<native_id>, or ticket ID/key"


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    rename = subparsers.add_parser("rename", help="Change a workstream's displayed name (not its branch or folder)")
    rename.add_argument("id", help=ID_HELP)
    rename.add_argument("slug", help="The new name")
    runtime.add_session_args(rename)

    summary = subparsers.add_parser("summary", help="Set a one-line summary that nothing automatic overwrites")
    summary.add_argument("id", help=ID_HELP)
    summary.add_argument("text")
    summary.add_argument("--source", default="user", choices=["user", "agent"], help="Who wrote the text")
    runtime.add_session_args(summary)


def _workstream_of(host: HostState, session: dict[str, Any]) -> WorkstreamEntry | None:
    ws_id = session.get("workstream_id")
    return next((w for w in host.workstreams if ws_id and w.id == ws_id), None)


def _writable_path(entry: WorkstreamEntry) -> Path:
    if entry.status != "ok":
        raise ValueError(f"{entry.id} is {entry.status}: {entry.reason}")
    return Path(entry.path)


def handle(args: argparse.Namespace) -> int:
    host = query.load_host()
    env = runtime.lifecycle_env(args.dir)
    try:
        target = targets.resolve(args.id, host, targets.settings_by_workstream(host), args)
        if target is None:
            return runtime.fail(f"no workstream or session found for {args.id}")
        kind, obj = target
        if args.command == "rename":
            entry = obj if kind == "workstream" else _workstream_of(host, obj)
            if entry is None:
                return runtime.fail(f"{args.id} is not part of a workstream")
            workstream_lc.rename(_writable_path(entry), args.slug, env=env)
            print(f"renamed: {entry.id}")
            return 0
        if kind == "session" and obj.get("role") == "lead" and (entry := _workstream_of(host, obj)):
            kind, obj = "workstream", entry
        if kind == "workstream":
            target_id = obj.id
            written = workstream_lc.set_summary(_writable_path(obj), args.text, source=args.source, env=env)
        else:
            target_id = obj["id"]
            written = session_lc.set_summary(target_id, args.text, source=args.source, env=env)
        outcome = "kept the user's summary" if written is None else "summary set"
        print(f"{outcome}: {target_id}")
    except (RecordError, ValueError, session_lc.CallingSessionError) as exc:
        return runtime.fail(str(exc))
    return 0
