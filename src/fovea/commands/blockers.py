"""Unpark workstreams whose blocking ticket has closed."""

from __future__ import annotations

import sys
from pathlib import Path

from fovea.adapters.tracker import TrackerError, github
from fovea.commands import runtime
from fovea.lifecycle import attention
from fovea.lifecycle import park as park_lc
from fovea.record import paths, query, store
from fovea.record.query import HostState, WorkstreamEntry
from fovea.record.schema import parse_time

FRESH_FOR = 60
# A pull request number works as a blocker too, and a landed one reports `merged`.
DONE_STATES = ("closed", "merged")


def repo_slug(worktree: str) -> str:
    gitdir = paths.git_dir(worktree)
    return paths.repo_slug(gitdir) if gitdir is not None else ""


def check(host: HostState, *, now: str, root: Path | None = None) -> bool:
    """True when a workstream was unparked, so the caller's host state is out of date."""
    released = False
    # Workstreams waiting on one blocker share its read; the throttle alone would release only the first.
    answers: dict[tuple[str, str], bool] = {}
    for entry in host.workstreams:
        if entry.status != "ok" or entry.record is None:
            continue
        until = (entry.record.get("park") or {}).get("until")
        if not until:
            continue
        blocker = str(until.get("repo", "")), str(until.get("id", ""))
        if blocker not in answers:
            answers[blocker] = _closed(entry, *blocker, now, root)
        if answers[blocker]:
            released = _release(entry, str(until["id"])) or released
    return released


def _closed(entry: WorkstreamEntry, slug: str, number: str, now: str, root: Path | None) -> bool:
    if slug.count("/") != 1 or not number.isdigit():
        return False
    owner, name = slug.split("/")
    cached = query.read_cache_issue(owner, name, int(number), root)
    if cached and _age(str(cached.get("read_at", "")), now) < FRESH_FOR:
        return False
    # Stamped before the read, so a failing tracker is not asked again on every list.
    store.write_cache_issue(owner, name, int(number), {"schema_version": 0, "read_at": now}, root)
    try:
        return github.fetch(slug, number, cwd=entry.path).state in DONE_STATES
    except (TrackerError, ValueError) as exc:
        print(f"warning: blocker {slug}#{number} not read: {exc}", file=sys.stderr)
        return False


def _age(start: str, now: str) -> float:
    try:
        return (parse_time(now) - parse_time(start)).total_seconds()
    except ValueError:
        return float("inf")


def _release(entry: WorkstreamEntry, number: str) -> bool:
    env = runtime.lifecycle_env(entry.path)
    if not park_lc.unpark(entry.path, env=env):
        return False
    attention.raise_workstream(
        entry.path, cause=park_lc.BLOCKER_CAUSE, request=f"#{number} closed; parked work can resume", env=env
    )
    return True
