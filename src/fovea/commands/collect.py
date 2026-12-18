"""Cross-host collection (B10): read each configured host's snapshot over `hc exec` into the disposable host cache.

A failed read keeps the last snapshot and its `read_at`, with `collect_error` marking it stale."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from fovea.adapters.ui import herdr
from fovea.contracts import HerdrMachine
from fovea.record import paths, query, store
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve_all
from fovea.ui.snapshot import SCHEMA_VERSION

FRESH_FOR = 60
DEFAULT_TIMEOUT = 8
HOST_KEY_RE = re.compile(r"^hosts\.([A-Za-z0-9_-]+)\.(command|path|timeout)$")


@dataclass(frozen=True)
class HostConfig:
    machine: str
    command: str = "fovea"
    path: str = ""
    timeout: int = DEFAULT_TIMEOUT


@dataclass
class Report:
    collected: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)


class CollectError(Exception):
    pass


def configured_hosts(ctx: SettingsContext) -> list[HostConfig]:
    found: dict[str, dict[str, Any]] = {}
    for key, value in resolve_all(ctx).items():
        match = HOST_KEY_RE.match(key)
        if match:
            found.setdefault(match.group(1), {})[match.group(2)] = value
    return [HostConfig(name, **found[name]) for name in sorted(found)]


def _entries(machine: str, root: Path | None) -> list[tuple[Path, dict[str, Any]]]:
    return [(f, s) for f, s in query.list_cache_host_files(root) if s.get("machine") == machine]


def errors(hosts: list[HostConfig], root: Path | None = None) -> list[tuple[str, str]]:
    """Each configured host whose last collection failed, with why."""
    found: list[tuple[str, str]] = []
    for host in hosts:
        attempts = sorted((str(s.get("attempted_at", "")), str(s.get("collect_error", "")))
                          for _, s in _entries(host.machine, root))
        latest = [why for at, why in attempts if at == attempts[-1][0] and why]
        if latest:
            found.append((host.machine, latest[-1]))
    return found


def _due(machine: str, now: str, root: Path | None) -> bool:
    last = max((str(s.get("attempted_at", "")) for _, s in _entries(machine, root)), default="")
    try:
        since = datetime.fromisoformat(now) - datetime.fromisoformat(last)
    except ValueError:
        return True
    return not 0 <= since.total_seconds() < FRESH_FOR


def _fetch(host: HostConfig, machine: HerdrMachine) -> dict[str, Any]:
    out = herdr.exec_on(machine.name, [host.command, "snapshot", "--host-json"], timeout=host.timeout, path=host.path)
    try:
        data = herdr.printable(json.loads(out))
    except ValueError as exc:
        raise CollectError("no snapshot in the reply") from exc
    version = data.get("schema_version") if isinstance(data, dict) else None
    if not isinstance(version, int) or isinstance(version, bool):
        raise CollectError("no snapshot in the reply")
    if version > SCHEMA_VERSION:
        raise CollectError(f"snapshot format v{version} is newer than this fovea reads")
    if not all(isinstance(data.get(k), list) for k in ("sessions", "workstreams", "running_checks")):
        raise CollectError("no snapshot in the reply: missing records")
    joins = data.get("joins", [])
    if not isinstance(joins, list) or not all(isinstance(j, dict) for j in joins):
        raise CollectError("no snapshot in the reply: malformed records")
    if not all(isinstance(e, dict) for k in ("sessions", "workstreams", "running_checks") for e in data[k]) or not all(
        isinstance(w.get("record"), (dict, type(None))) for w in data["workstreams"]
    ):
        raise CollectError("no snapshot in the reply: malformed records")
    return dict(data)


def _check_identity(data: dict[str, Any], machine: HerdrMachine, local_host_id: str) -> tuple[str, str]:
    core_id, host_id = str(data.get("herdr_core_id") or ""), str(data.get("host_id") or "")
    if not machine.core_id or core_id != machine.core_id:
        raise CollectError(
            f"herdr core ID mismatch: hc knows {machine.core_id or 'none'}, the snapshot says {core_id or 'none'}"
        )
    try:
        paths.cache_host_path(host_id)
    except ValueError as exc:
        raise CollectError(f"unusable host ID {host_id!r}") from exc
    if host_id == local_host_id:
        raise CollectError("the snapshot carries this host's ID")
    return core_id, host_id


def _bind(core_id: str, host_id: str, root: Path | None) -> None:
    try:
        bindings = query.read_host_bindings(root)
    except query.UnreadableRecord as exc:
        raise CollectError(f"cannot check identity: {exc}") from exc
    for bound_core, bound_host in bindings.items():
        if (bound_core == core_id) != (bound_host == host_id):
            raise CollectError(
                f"core {bound_core} is bound to host {bound_host}; if the change is intended, "
                f"remove that entry from {paths.host_bindings_path(root)}"
            )
    if core_id not in bindings:
        store.write_host_bindings({**bindings, core_id: host_id}, root)


def _superseded(machine: str, now: str, root: Path | None) -> bool:
    return any(str(s.get("attempted_at", "")) > now for _, s in _entries(machine, root))


def _last_read(machine: str, root: Path | None) -> str:
    return max((str(s.get("read_at", "")) for _, s in _entries(machine, root)), default="")


def _mark_failed(machine: str, why: str, now: str, seen: str, root: Path | None) -> None:
    # Times have one-second resolution, so a read that landed during this attempt can tie with it.
    if seen != now and _last_read(machine, root) == now:
        return
    entries = _entries(machine, root)
    if not entries:
        entries = [(paths.cache_host_path(machine, root),
                    {"schema_version": SCHEMA_VERSION, "host_id": machine, "machine": machine, "read_at": ""})]
    for file, snapshot in entries:
        store.write_cache_host(file.stem, {**snapshot, "attempted_at": now, "collect_error": why}, root)


def _keep(machine: str, host_id: str, data: dict[str, Any], now: str, root: Path | None) -> None:
    for file, snapshot in _entries(machine, root):
        if file.stem == host_id:
            continue
        if "sessions" not in snapshot:
            store.remove_cache_file(file)
        else:
            why = f"{machine} now reports another host"
            store.write_cache_host(file.stem, {**snapshot, "collect_error": why}, root)
    kept = {k: v for k, v in data.items() if k != "collect_error"}
    store.write_cache_host(host_id, {**kept, "machine": machine, "read_at": now, "attempted_at": now}, root)


def _probe(host: HostConfig, machine: HerdrMachine | None) -> tuple[dict[str, Any] | None, str]:
    """The host's snapshot, or None and why it could not be read."""
    try:
        if machine is None:
            raise CollectError(f"no hc machine named {host.machine}")
        return _fetch(host, machine), ""
    except (herdr.HerdrError, CollectError) as exc:
        return None, str(exc)


def _store(
    host: HostConfig, machine: HerdrMachine | None, data: dict[str, Any] | None, failure: str,
    now: str, seen: str, local_host_id: str, root: Path | None,
) -> str:
    """Returns why the host counts as not read, or "" once its snapshot is cached."""
    with store.host_cache_lock(root):
        if _superseded(host.machine, now, root):
            return failure
        if data is not None and machine is not None:
            try:
                core_id, host_id = _check_identity(data, machine, local_host_id)
                _bind(core_id, host_id, root)
                _keep(host.machine, host_id, data, now, root)
                return ""
            except CollectError as exc:
                failure = str(exc)
        _mark_failed(host.machine, failure, now, seen, root)
    return failure


def collect(
    hosts: list[HostConfig], *, now: str, local_host_id: str, force: bool = False, root: Path | None = None
) -> Report:
    report = Report()
    due = [h for h in hosts if force or _due(h.machine, now, root)]
    if not due:
        return report
    known: dict[str, HerdrMachine] = {}
    probed: list[tuple[dict[str, Any] | None, str]]
    seen = {h.machine: _last_read(h.machine, root) for h in due}
    try:
        known = herdr.machines()
    except herdr.HerdrError as exc:
        probed = [(None, str(exc))] * len(due)
    else:
        from concurrent.futures import ThreadPoolExecutor

        # An unreachable host takes its whole timeout, so none waits for another.
        with ThreadPoolExecutor(max_workers=len(due)) as pool:
            probed = list(pool.map(lambda h: _probe(h, known.get(h.machine)), due))
    for host, (data, why) in zip(due, probed, strict=True):
        failure = _store(host, known.get(host.machine), data, why, now, seen[host.machine], local_host_id, root)
        if failure:
            report.failed.append((host.machine, failure))
        else:
            report.collected.append(host.machine)
    return report
