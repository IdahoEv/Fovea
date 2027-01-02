"""`fovea park <id>` and `fovea unpark <id>`."""

from __future__ import annotations

import argparse
import re
import shlex

from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.adapters.tracker import TrackerError, github
from fovea.commands import blockers, runtime, snapshot, targets
from fovea.lifecycle import attention
from fovea.lifecycle import park as park_lc
from fovea.record import paths, query
from fovea.record.query import WorkstreamEntry
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve
from fovea.ui import triage
from fovea.ui.parked import owes_cleanup

REFUSED = 3
_TICKET = re.compile(r"#?([0-9]+)")


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    park = subparsers.add_parser("park", help="Set a workstream aside: its alerts are muted until you return")
    park.add_argument("--reason", default="", help="Why it is parked")
    park.add_argument("--until", default="", metavar="'#N'", help="Unpark when this GitHub issue or pull request closes")
    unpark = subparsers.add_parser("unpark", help="Return a parked workstream to the list")
    for cmd in (park, unpark):
        cmd.add_argument("id", help="ws-<id> or ticket ID/key")
        cmd.add_argument("--host", default="", help="The host the row is from")
        runtime.add_session_args(cmd)


def _other_host(args: argparse.Namespace) -> str:
    """The name of the other host that holds `id`, or ""."""
    local = JsonlSink(paths.telemetry_dir()).host_id()
    for cached in triage.latest_per_host(query.list_cache_hosts()):
        host_id = str(cached.get("host_id", ""))
        if host_id in ("", local):
            continue
        host, _ = triage.host_state(cached)
        if targets.resolve(args.id, host, {}, args) is not None:
            return triage.remote_name(cached)
    return ""


def _is_remote(host: str) -> bool:
    return bool(host) and not snapshot.is_local_host(host)


def _local(args: argparse.Namespace) -> WorkstreamEntry | None:
    if _is_remote(args.host):
        return None
    host = query.load_host()
    found = targets.resolve(args.id, host, targets.settings_by_workstream(host), args)
    if found is None:
        return None
    kind = found[0]
    obj: WorkstreamEntry = found[1]
    if kind != "workstream":
        raise ValueError(f"only a workstream can be parked; {args.id} is a {kind}")
    if obj.status != "ok":
        raise ValueError(f"{obj.id} is {obj.status}: {obj.reason}")
    return obj


def _blocker(entry: WorkstreamEntry, wanted: str) -> dict[str, str]:
    match = _TICKET.fullmatch(wanted)
    if match is None:
        raise ValueError(f"--until takes an issue number such as '#12', not {wanted!r}")
    number = match.group(1)
    provider = str(resolve("tracker.provider", runtime.settings_for(entry.path)) or "github")
    if provider != "github":
        raise ValueError(f"--until refused: Fovea cannot tell when a {provider} ticket closes")
    # Stored with the blocker, so the release check reads the repository validated here.
    repo = blockers.repo_slug(entry.path)
    if repo.count("/") != 1:
        raise ValueError("--until refused: this checkout's `origin` remote names no owner/name repository")
    try:
        state = github.fetch(repo, number, cwd=entry.path).state
    except (TrackerError, ValueError) as exc:
        raise ValueError(f"--until refused: cannot read #{number}: {exc}") from exc
    if state != "open":
        raise ValueError(f"--until refused: #{number} is already {state}")
    return {"provider": provider, "id": number, "repo": repo}


def _command_line(args: argparse.Namespace) -> str:
    words = ["fovea", args.command, args.id]
    for flag in ("reason", "until"):
        if value := " ".join(getattr(args, flag, "").split()):
            words += [f"--{flag}", value]
    return shlex.join(words)


def _run(args: argparse.Namespace) -> int:
    entry = _local(args)
    if entry is None:
        machine = _other_host(args) or (args.host if _is_remote(args.host) else "")
        if machine:
            return runtime.fail(
                f"{args.id} belongs to host {machine}; nothing was changed here.\n"
                f"Run it there: {_command_line(args)}",
                REFUSED,
            )
        return runtime.fail(f"no workstream found for {args.id}")
    env = runtime.lifecycle_env(entry.path)
    if args.command == "unpark":
        removed = park_lc.unpark(entry.path, env=env)
        print(f"unparked: {entry.id}" if removed else f"not parked: {entry.id}")
        return 0
    causes = (e.get("cause") for e in attention.open_entries(entry.record or {}))
    if owes_cleanup(entry.cleanup, causes):
        raise ValueError(f"park refused: {entry.id} still owes a cleanup; run `fovea finish` first")
    until = _blocker(entry, args.until) if args.until else None
    park_lc.park(entry.path, reason=" ".join(args.reason.split()), until=until, env=env)
    print(f"parked: {entry.id}")
    return 0


def handle(args: argparse.Namespace) -> int:
    try:
        return _run(args)
    except (RecordError, OSError, ValueError) as exc:
        return runtime.fail(str(exc))
