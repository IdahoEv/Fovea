"""`fovea clear-alert <id>` and `fovea clear-stale`: tidy the list without touching the work."""

from __future__ import annotations

import argparse
from typing import Any

from fovea.commands import pr_cache, runtime, shadows, targets
from fovea.lifecycle import attention
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query, store
from fovea.record.query import HostState, WorkstreamEntry
from fovea.record.schema import RecordError, utc_now
from fovea.settings.resolve import resolve_all
from fovea.ui import tags, triage, view

READY_STAYS = "ready to merge is derived from the PR and its reviews; it can't be cleared by hand"


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    alert = subparsers.add_parser("clear-alert", help="Remove [!] without touching the session or the work")
    alert.add_argument("id", help="ws-<id>, <tool>-<native_id>, or ticket ID/key")
    runtime.add_session_args(alert)

    subparsers.add_parser("clear-stale", help="Remove stale entries from other hosts until those hosts report")


def _ready_to_merge(entry: WorkstreamEntry) -> bool:
    if entry.record is None or entry.status != "ok":
        return False
    pr_entry = pr_cache.entries(pr_cache.targets(HostState(sessions=(), workstreams=(entry,)))).get(entry.id)
    values = resolve_all(runtime.settings_for(entry.path))
    return view.merge_readiness(entry.record, values, pr_entry, utc_now()).ready


def _derived(records: list[Any]) -> list[str]:
    return sorted(
        {str(a.get("cause")) for r in records for a in tags.open_attention(r)} & set(attention.DERIVED_CAUSES)
    )


def _clear_alert(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    host = query.load_host()
    target = targets.resolve(args.id, host, targets.settings_by_workstream(host), args)
    if target is None:
        return runtime.fail(f"no workstream or session found for {args.id}")
    kind, obj = target
    entry: WorkstreamEntry | None = obj if kind == "workstream" else None
    sessions = [obj] if entry is None else [s for s in host.sessions if s.get("workstream_id") == entry.id]
    shown = _with_hidden(host, entry, sessions)
    cleared = _clear(entry, shown, env)
    # A lead's row is its workstream's row, so it carries that workstream's derived alert.
    row = entry
    if row is None and sessions[0].get("role") == "lead":
        row = targets.workstream_of(host, sessions[0])
    ready = row is not None and _ready_to_merge(row)
    held = _workstream_hint(row) if entry is None else ""
    if cleared:
        print(f"cleared {cleared} alert(s)")
        if held:
            print(f"still flagged: {held}")
        if ready:
            print(f"still flagged: {READY_STAYS}")
        return 0
    derived = _derived(([entry.record] if entry is not None else []) + shown)
    if derived:
        return runtime.fail(f"{', '.join(derived)} can't be cleared by hand; it ends when its cause does")
    if held:
        return runtime.fail(held)
    if ready:
        return runtime.fail(READY_STAYS)
    if entry is not None and entry.status != "ok":
        return runtime.fail(f"{entry.id} is {entry.status}: {entry.reason}")
    return runtime.fail(f"no alert to clear on {args.id}")


def _with_hidden(
    host: HostState, entry: WorkstreamEntry | None, sessions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """`sessions` plus those whose alerts the list shows on their rows."""
    listed = shadows.resolve(host)
    ids = {str(s.get("id", "")) for s in sessions}
    if entry is not None:
        ids |= {str(s.get("id", "")) for s in listed.host.sessions if s.get("workstream_id") == entry.id}
    ids = listed.standing_for(ids)
    return [s for s in host.sessions if str(s.get("id", "")) in ids]


def _workstream_hint(row: WorkstreamEntry | None) -> str:
    """A session ID clears that session only, so name the command for the workstream's own alerts."""
    if row is None or row.status != "ok":
        return ""
    if all(a.get("cause") in attention.DERIVED_CAUSES for a in tags.open_attention(row.record)):
        return ""
    return f"the workstream has its own alert: fovea clear-alert {row.id}"


def _clear(entry: WorkstreamEntry | None, sessions: list[dict[str, Any]], env: LifecycleEnv) -> int:
    count = 0
    if entry is not None and entry.status == "ok" and tags.open_attention(entry.record):
        count += len(
            attention.clear_workstream(
                entry.path, cleared_by="clear_alert", env=env, keep=attention.DERIVED_CAUSES
            )
        )
    for session in sessions:
        if tags.open_attention(session):
            count += len(
                attention.clear_session(
                    str(session["id"]), cleared_by="clear_alert", resolution="unknown", env=env,
                    keep=attention.DERIVED_CAUSES,
                )
            )
    return count


def _clear_stale() -> int:
    now = utc_now()
    with store.host_cache_lock():
        stale = [(path, snap) for path, snap in query.list_cache_host_files() if triage.is_stale(snap, now)]
        for path, _ in stale:
            store.remove_cache_file(path)
    if not stale:
        print("no stale entries")
        return 0
    hosts = ", ".join(triage.host_label(str(snap.get("host_id", ""))) for _, snap in stale)
    print(f"cleared {len(stale)} stale host report(s): {hosts}")
    return 0


def handle(args: argparse.Namespace) -> int:
    try:
        return _clear_stale() if args.command == "clear-stale" else _clear_alert(args)
    except (RecordError, OSError, ValueError, session_lc.CallingSessionError) as exc:
        return runtime.fail(str(exc))
