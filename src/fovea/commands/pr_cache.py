"""GitHub PR refresh into the disposable PR cache (B11): `fovea list` reads what is due, `fovea refresh` forces it."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from itertools import batched
from pathlib import Path
from typing import Any

from fovea.adapters.forge import github as forge
from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.commands import blockers, collect, runtime
from fovea.contracts import PrStatus
from fovea.lifecycle import pr as pr_lc
from fovea.record import paths, query, store
from fovea.record.query import HostState, WorkstreamEntry
from fovea.record.schema import RecordError, utc_now
from fovea.settings.layers import load_context

FRESH_FOR = 60
RATE_LIMIT_BACKOFF = 300
# A rate limit stops the next batch, so this is also how many calls can still hit one.
BATCH = 4

Fetch = Callable[[str, int], PrStatus]
SETTLED = ("merged", "closed")


@dataclass(frozen=True)
class Target:
    workstream_id: str
    repo: str
    number: int
    worktree: str = field(default="", compare=False)

    @property
    def label(self) -> str:
        return f"{self.repo}#{self.number}"

    def read(self, root: Path | None = None) -> dict[str, Any] | None:
        owner, name = self.repo.split("/", 1)
        return query.read_cache_pr(owner, name, self.number, root)

    def write(self, entry: dict[str, Any], root: Path | None = None) -> None:
        owner, name = self.repo.split("/", 1)
        store.write_cache_pr(owner, name, self.number, entry, root)


@dataclass
class RefreshReport:
    read: list[Target] = field(default_factory=list)
    failed: list[tuple[Target, str]] = field(default_factory=list)
    deferred: list[Target] = field(default_factory=list)
    settled: list[Target] = field(default_factory=list)
    rate_limited: bool = False


def fetch_status(repo: str, number: int) -> PrStatus:
    return forge.pr_status(repo, number)


def _seconds_between(start: str, end: str) -> float | None:
    try:
        return (datetime.fromisoformat(end.replace("Z", "+00:00"))
                - datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds()
    except ValueError:
        return None


def _due(entry: dict[str, Any] | None, now: str, *, force: bool) -> bool:
    if entry is None:
        return True
    since = _seconds_between(str(entry.get("attempted_at", "")), now)
    if since is None:
        return True
    if _backing_off(entry, now):
        return False
    return force or since >= FRESH_FOR


def _backing_off(entry: dict[str, Any] | None, now: str) -> bool:
    since = _seconds_between(str((entry or {}).get("attempted_at", "")), now)
    return bool(entry and entry.get("rate_limited") and since is not None and since < RATE_LIMIT_BACKOFF)


def repo_slug_of(worktree: str) -> str:
    gitdir = paths.git_dir(worktree)
    return paths.repo_slug(gitdir) if gitdir is not None else ""


def targets(host: HostState) -> list[Target]:
    """The open PR of each readable workstream whose origin names a GitHub `owner/repo`."""
    found: list[Target] = []
    for entry in host.workstreams:
        if entry.status != "ok" or entry.record is None:
            continue
        open_prs = [p for p in entry.record.get("prs", []) if isinstance(p, dict) and p.get("state") == "open"]
        slug = repo_slug_of(entry.path) if open_prs else ""
        if open_prs and slug.count("/") == 1:
            found.append(Target(entry.id, slug, int(open_prs[-1]["number"]), entry.path))
    return found


def _read_into(target: Target, status: PrStatus, now: str) -> dict[str, Any]:
    pr = asdict(status)
    del pr["number"]
    return {"schema_version": 0, "repo": target.repo, "number": target.number, "attempted_at": now,
            "read_at": now, "pr": pr}


def _failed_into(
    previous: dict[str, Any] | None, target: Target, message: str, now: str, *, limited: bool
) -> dict[str, Any]:
    kept: dict[str, Any] = {k: previous[k] for k in ("read_at", "pr") if previous and k in previous}
    entry: dict[str, Any] = {"schema_version": 0, "repo": target.repo, "number": target.number, "attempted_at": now, **kept,
             "error": message}
    if limited:
        entry["rate_limited"] = True
    return entry


def _select(
    found: list[Target], now: str, report: RefreshReport, *, force: bool, root: Path | None
) -> list[tuple[Target, dict[str, Any] | None]]:
    """The PRs to read, with their cached entries. One that is backing off defers itself and all after it."""
    chosen: list[tuple[Target, dict[str, Any] | None]] = []
    for target in found:
        previous = target.read(root)
        if not report.rate_limited and force and _backing_off(previous, now):
            report.deferred.append(target)
            report.rate_limited = True
        elif _due(previous, now, force=force):
            if report.rate_limited:
                report.deferred.append(target)
            else:
                chosen.append((target, previous))
    return chosen


def refresh(
    found: list[Target],
    *,
    now: str,
    fetch: Fetch | None = None,
    force: bool = False,
    root: Path | None = None,
) -> RefreshReport:
    """Read each due PR, a batch at a time. A failure keeps the last values; a rate limit stops later batches."""
    from concurrent.futures import ThreadPoolExecutor

    read = fetch or fetch_status
    report = RefreshReport()

    def attempt(chosen: tuple[Target, dict[str, Any] | None]) -> PrStatus | forge.ForgeError:
        try:
            return read(chosen[0].repo, chosen[0].number)
        except forge.ForgeError as exc:
            return exc

    limited = False
    with ThreadPoolExecutor(max_workers=BATCH) as pool:
        for batch in batched(_select(found, now, report, force=force, root=root), BATCH, strict=False):
            if limited:
                report.deferred.extend(target for target, _ in batch)
                continue
            for (target, previous), result in zip(batch, list(pool.map(attempt, batch)), strict=True):
                if isinstance(result, forge.ForgeError):
                    over = isinstance(result, forge.RateLimited)
                    target.write(_failed_into(previous, target, str(result), now, limited=over), root)
                    report.failed.append((target, str(result)))
                    limited = limited or over
                    continue
                target.write(_read_into(target, result, now), root)
                report.read.append(target)
                if result.state in SETTLED and _record_outcome(target, result, root):
                    report.settled.append(target)
    report.rate_limited = report.rate_limited or limited
    return report


def _record_outcome(target: Target, status: PrStatus, root: Path | None) -> bool:
    """A PR merged or closed on GitHub updates the workstream record, which turns a merged entry `DONE`.
    A failed write is left for the next refresh, which still sees the PR open in the record."""
    if not target.worktree:
        return False
    env = runtime.lifecycle_env(target.worktree)
    try:
        pr_lc.record_pr(target.worktree, number=target.number, state=status.state, url=status.url,
                        merged_at=status.merged_at, env=replace(env, state_root=root) if root else env)
    except (OSError, ValueError, RecordError):
        return False
    return True


def entries(found: list[Target], root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Each workstream's cache entry for its open PR, keyed by workstream id."""
    out: dict[str, dict[str, Any]] = {}
    for target in found:
        entry = target.read(root)
        if entry is not None:
            out[target.workstream_id] = entry
    return out


def entry_for(workstream: WorkstreamEntry, number: int, root: Path | None = None) -> dict[str, Any] | None:
    """The cache entry for one of a workstream's PRs, open or not; `targets` lists only open ones."""
    slug = repo_slug_of(workstream.path) if number else ""
    return Target(workstream.id, slug, number).read(root) if slug.count("/") == 1 else None


def _age(start: str, now: str) -> str:
    seconds = _seconds_between(start, now)
    if seconds is None:
        return "an unknown time"
    seconds = max(0, int(seconds))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def describe(target: Target, entry: dict[str, Any] | None, now: str) -> str:
    if entry is None:
        return f"{target.label}: not read"
    if not entry.get("error"):
        return f"{target.label}: read {_age(str(entry.get('read_at', '')), now)} ago"
    kept = (
        f"keeping values read {_age(str(entry['read_at']), now)} ago" if entry.get("read_at") else "no values yet"
    )
    return f"{target.label}: refresh failed ({entry['error']}); {kept}"


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = subparsers.add_parser("refresh", help="Read open PRs from GitHub and configured hosts' snapshots now")
    cmd.add_argument("--json", action="store_true")
    cmd.add_argument("--due", action="store_true", help=f"Skip what was read in the last {FRESH_FOR} seconds")


def handle(args: argparse.Namespace) -> int:
    now = utc_now()
    host = query.load_host()
    blockers.check(host, now=now)
    found = targets(host)
    report = refresh(found, now=now, force=not args.due)
    cache = entries(found)
    hosts = collect.collect(
        collect.configured_hosts(load_context()), now=now,
        local_host_id=JsonlSink(paths.telemetry_dir()).host_id(), force=not args.due,
    )
    if args.json:
        print(json.dumps({"read_at": now, "rate_limited": report.rate_limited, "prs": [
            {"workstream_id": t.workstream_id, "repo": t.repo, "number": t.number, **cache.get(t.workstream_id, {})}
            for t in found
        ], "hosts": [
            *({"machine": m, "error": ""} for m in hosts.collected),
            *({"machine": m, "error": why} for m, why in hosts.failed),
        ]}, indent=2))
    else:
        for target in found:
            line = describe(target, cache.get(target.workstream_id), now)
            print(f"{target.label}: read" if target in report.read else line)
        if report.deferred:
            print(f"rate limited by GitHub; {len(report.deferred)} PR(s) not refreshed")
        if not found:
            print("No open PRs to refresh.")
        for machine in hosts.collected:
            print(f"{machine}: read")
        for machine, why in hosts.failed:
            print(f"{machine}: not read ({why})")
    return 1 if report.failed or report.deferred or hosts.failed else 0
