"""Read-only queries over session, workstream, index, project, reading, and cache files."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fovea.record import paths
from fovea.record.files import read_json
from fovea.record.migrate import convert_legacy, is_legacy, load_chain, recover_clobbered
from fovea.record.schema import SCHEMA_VERSION, utc_now

READ_RETRIES = 3
READ_RETRY_DELAY = 0.05


@dataclass(frozen=True)
class WorkstreamRead:
    path: Path
    record: dict[str, Any]
    legacy: bool
    source: str  # "record" | "chain"


class UnreadableRecord(Exception):
    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"{path}: {reason}")


def _read_object(path: Path) -> dict[str, Any] | None:
    try:
        data = read_json(path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise UnreadableRecord(path, str(exc)) from exc
    if not isinstance(data, dict):
        raise UnreadableRecord(path, "not a JSON object")
    return data


def read_session(session_id: str, root: Path | None = None) -> dict[str, Any] | None:
    return _read_object(paths.session_path(session_id, root))


def list_sessions(root: Path | None = None) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    directory = paths.sessions_dir(root)
    if not directory.is_dir():
        return sessions
    for file in sorted(directory.glob("*.json")):
        try:
            data = _read_object(file)
        except UnreadableRecord:
            continue
        if data is not None:
            sessions.append(data)
    return sessions


def read_last_good(gitdir: Path, branch: str) -> dict[str, Any] | None:
    """Fovea's own last write of this worktree's record for `branch`, or None when absent, unreadable or stale.

    An empty `branch` is a detached HEAD; mid-rebase, the branch being rebased stands in for it. Outside a
    rebase a detached HEAD matches nothing, since two unrelated detached checkouts share the empty branch.
    """
    data = _read_optional(paths.last_good_path(gitdir))
    if data is None or data.get("schema_version") != SCHEMA_VERSION or not data.get("id"):
        return None
    expected = branch or paths.rebasing_branch(gitdir)
    return data if expected and expected == data.get("branch") else None


def read_workstream(worktree: str | Path, *, now: str | None = None) -> WorkstreamRead | None:
    """Read `<worktree>/.workstream.json` (v0 or legacy) or a legacy `<git-dir>/chain`.

    Legacy records come back converted in memory; nothing is written. A legacy rewrite of a v0 record is laid
    over Fovea's last-good copy and keeps its `id`; any other legacy record has an empty `id`.
    """
    wt = Path(worktree)
    path = paths.workstream_path(wt)
    data = _read_object(path)
    gitdir = paths.git_dir(wt)
    branch = paths.current_branch(gitdir) if gitdir is not None else ""
    source = "record"
    if data is None:
        data = load_chain(gitdir, branch) if gitdir is not None else None
        source = "chain"
        if data is None:
            return None
    if not is_legacy(data):
        return WorkstreamRead(path=path, record=data, legacy=False, source=source)
    converted = convert_legacy(data, branch=branch, now=now or utc_now(), new_id="")
    last_good = read_last_good(gitdir, branch) if source == "record" and gitdir is not None else None
    if last_good is not None:
        converted = recover_clobbered(converted, last_good)
    return WorkstreamRead(path=path, record=converted, legacy=True, source=source)


def read_index(workstream_id: str, root: Path | None = None) -> dict[str, Any] | None:
    return _read_object(paths.index_path(workstream_id, root))


def list_index(root: Path | None = None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    directory = paths.open_dir(root)
    if not directory.is_dir():
        return entries
    for file in sorted(directory.glob("ws-*.json")):
        try:
            data = _read_object(file)
        except UnreadableRecord:
            continue
        if data is not None:
            entries.append(data)
    return entries


def read_projects(root: Path | None = None) -> dict[str, Any]:
    try:
        data = _read_object(paths.projects_path(root))
    except UnreadableRecord:
        return {"schema_version": 0, "projects": {}}
    return data or {"schema_version": 0, "projects": {}}


def known_repos(host: HostState, root: Path | None = None) -> list[str]:
    """Git common dirs to scan for worktrees: registered projects plus repos the records point into."""
    repos = {str(k) for k in read_projects(root).get("projects", {})}
    places = [w.path for w in host.workstreams if w.path]
    places += [str(s["cwd"]) for s in host.sessions if isinstance(s.get("cwd"), str) and s["cwd"]]
    for place in places:
        worktree = paths.find_worktree_root(place) if Path(place).exists() else None
        gitdir = paths.git_dir(worktree) if worktree is not None else None
        if gitdir is not None:
            repos.add(str(paths.common_dir(gitdir)))
    return sorted(repos)


def _read_optional(path: Path) -> dict[str, Any] | None:
    try:
        return _read_object(path)
    except UnreadableRecord:
        return None


def read_reading(session_id: str, root: Path | None = None) -> dict[str, Any] | None:
    return _read_optional(paths.readings_path(session_id, root))


def list_readings(root: Path | None = None) -> dict[str, dict[str, Any]]:
    directory = (root or paths.state_root()) / "readings"
    out: dict[str, dict[str, Any]] = {}
    if directory.is_dir():
        for file in sorted(directory.glob("*.json")):
            data = _read_optional(file)
            if data is not None:
                out[file.stem] = data
    return out


def read_cache_host(host_id: str, root: Path | None = None) -> dict[str, Any] | None:
    return _read_optional(paths.cache_host_path(host_id, root))


def list_cache_host_files(root: Path | None = None) -> list[tuple[Path, dict[str, Any]]]:
    """Each cached host snapshot with its file. An unreadable file stays as its bare host ID so the host
    shows as unknown."""
    directory = (root or paths.state_root()) / "cache" / "hosts"
    if not directory.is_dir():
        return []
    return [(file, _read_optional(file) or {"host_id": file.stem}) for file in sorted(directory.glob("*.json"))]


def list_cache_hosts(root: Path | None = None) -> list[dict[str, Any]]:
    return [snapshot for _, snapshot in list_cache_host_files(root)]


def read_cache_pr(owner: str, repo: str, number: int, root: Path | None = None) -> dict[str, Any] | None:
    return _read_optional(paths.cache_pr_path(owner, repo, number, root))


@dataclass(frozen=True)
class WorkstreamEntry:
    id: str
    path: str
    status: str  # "ok" | "gone" (worktree missing) | "unreadable"
    record: dict[str, Any] | None
    reason: str = ""


@dataclass(frozen=True)
class HostState:
    sessions: tuple[dict[str, Any], ...]
    workstreams: tuple[WorkstreamEntry, ...]
    readings: dict[str, dict[str, Any]] = field(default_factory=dict)


def _read_workstream_retrying(path: str) -> WorkstreamRead | None:
    """A writer that bypasses Fovea may leave a partial file for a moment; retry before calling it unreadable."""
    for attempt in range(READ_RETRIES):
        try:
            return read_workstream(path)
        except UnreadableRecord:
            if attempt == READ_RETRIES - 1:
                raise
            time.sleep(READ_RETRY_DELAY)
    return None


def load_workstream_entry(entry: dict[str, Any]) -> WorkstreamEntry:
    ws_id = str(entry.get("id", ""))
    path = str(entry.get("path", ""))
    if not path or not Path(path).is_dir():
        return WorkstreamEntry(ws_id, path, "gone", None, "worktree is missing")
    try:
        read = _read_workstream_retrying(path)
    except UnreadableRecord as exc:
        return WorkstreamEntry(ws_id, path, "unreadable", None, exc.reason)
    if read is None:
        return WorkstreamEntry(ws_id, path, "unreadable", None, "no .workstream.json in the worktree")
    if read.legacy and not read.record.get("id"):
        # The index entry already ties this worktree to ws_id; the next write assigns the same id.
        return WorkstreamEntry(ws_id, path, "ok", {**read.record, "id": ws_id})
    if read.record.get("id") != ws_id:
        return WorkstreamEntry(ws_id, path, "unreadable", read.record, "record id does not match the index entry")
    return WorkstreamEntry(ws_id, path, "ok", read.record)


def load_host(root: Path | None = None) -> HostState:
    """Every session record and open-workstream index entry on this host, with each worktree's record."""
    workstreams: list[WorkstreamEntry] = []
    directory = paths.open_dir(root)
    for file in sorted(directory.glob("ws-*.json")) if directory.is_dir() else []:
        try:
            data = _read_object(file)
        except UnreadableRecord as exc:
            workstreams.append(WorkstreamEntry(file.stem, "", "unreadable", None, f"index entry: {exc.reason}"))
            continue
        if data is not None:
            workstreams.append(load_workstream_entry(data))
    return HostState(
        sessions=tuple(list_sessions(root)), workstreams=tuple(workstreams), readings=list_readings(root)
    )
