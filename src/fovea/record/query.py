"""Read-only queries over session, workstream, index, project, reading, and cache files."""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from fovea.record import paths
from fovea.record.files import read_json
from fovea.record.migrate import convert_legacy, is_legacy, load_chain, recover_clobbered
from fovea.record.schema import SCHEMA_VERSION, utc_now

READ_RETRIES = 3
READ_RETRY_DELAY = 0.05


def takes_over(job: dict[str, Any], parked_id: str) -> bool:
    """Whether a job still takes its parked session's link: not once it is linked, marked or already adopted."""
    return not (job.get("workstream_id") or job.get("purpose") or job.get("previous_id") == parked_id)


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


def read_last_good_record(
    worktree: str | Path, workstream_id: str, root: Path | None = None
) -> dict[str, Any] | None:
    data = _read_optional(paths.last_good_path(worktree, root))
    if data is None or data.get("schema_version") != SCHEMA_VERSION or data.get("id") != workstream_id:
        return None
    return data


def read_last_good(worktree: str | Path, branch: str, root: Path | None = None) -> dict[str, Any] | None:
    """Fovea's own last write of this worktree's record for `branch`, or None when absent, unreadable or stale.

    An empty `branch` is a detached HEAD; mid-rebase, the branch being rebased stands in for it. Outside a
    rebase a detached HEAD matches nothing, since two unrelated detached checkouts share the empty branch.
    """
    data = _read_optional(paths.last_good_path(worktree, root))
    if data is None or data.get("schema_version") != SCHEMA_VERSION or not data.get("id"):
        return None
    gitdir = paths.git_dir(worktree)
    expected = branch or (paths.rebasing_branch(gitdir) if gitdir is not None else "")
    return data if expected and expected == data.get("branch") else None


def read_workstream(
    worktree: str | Path, *, now: str | None = None, root: Path | None = None
) -> WorkstreamRead | None:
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
    last_good = read_last_good(wt, branch, root) if source == "record" else None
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


def read_hidden(root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Rows hidden on this machine, keyed by the row's stable key. Unreadable entries count as nothing hidden."""
    try:
        data = _read_object(paths.hidden_path(root))
    except UnreadableRecord:
        return {}
    if data is None or data.get("schema_version") != SCHEMA_VERSION:
        return {}
    raw = data.get("hidden")
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict) and k}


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


def read_host_bindings(root: Path | None = None) -> dict[str, str]:
    """Herdr core ID to Fovea host ID. Raises when the file exists but can't be trusted."""
    path = paths.host_bindings_path(root)
    data = _read_object(path)
    if data is None:
        return {}
    bindings = data.get("bindings")
    if data.get("schema_version") != SCHEMA_VERSION or not isinstance(bindings, dict):
        raise UnreadableRecord(path, "not a host bindings file")
    return {str(k): str(v) for k, v in bindings.items()}


UNSUPPORTED_SCHEMA = "schema_version_unsupported"
_IDENTITY_KEYS = ("schema_version", "id", "tool", "native_id", "workstream_id", "role", "cwd", "repo")


def newer_schema(data: Any) -> bool:
    version = data.get("schema_version") if isinstance(data, dict) else None
    return isinstance(version, int) and version > SCHEMA_VERSION


def readable_session(session: dict[str, Any]) -> dict[str, Any]:
    """A record from a newer Fovea keeps only what identifies it; its other fields may have changed meaning."""
    if not newer_schema(session):
        return session
    kept = {k: session[k] for k in _IDENTITY_KEYS if k in session}
    return {**kept, "state": "open"}


def readable_entry(entry: WorkstreamEntry) -> WorkstreamEntry:
    if not newer_schema(entry.record):
        return entry
    return WorkstreamEntry(
        entry.id, entry.path, "unreadable", None, UNSUPPORTED_SCHEMA, entry.cleanup, entry.repo,
        entry.common_dir,
    )


def cleanup_of(index: dict[str, Any]) -> dict[str, Any] | None:
    found = index.get("cleanup")
    if not isinstance(found, dict) or not isinstance(found.get("record"), dict):
        return None
    return found if all(found.get(k) for k in ("base_worktree", "branch", "head")) else None


def _cleanup_checkout_elsewhere(loaded: WorkstreamEntry, cleanup: dict[str, Any], ws_id: str) -> bool:
    if loaded.status == "ok":
        branch = str((loaded.record or {}).get("branch") or "")
        return bool(branch) and branch != str(cleanup["branch"])
    if loaded.status == "unreadable" and loaded.record is not None:
        other_id = str(loaded.record.get("id") or "")
        return bool(other_id) and other_id != ws_id
    return False


def read_cache_pr(owner: str, repo: str, number: int, root: Path | None = None) -> dict[str, Any] | None:
    return _read_optional(paths.cache_pr_path(owner, repo, number, root))


def read_cache_issue(owner: str, repo: str, number: int, root: Path | None = None) -> dict[str, Any] | None:
    return _read_optional(paths.cache_issue_path(owner, repo, number, root))


@dataclass(frozen=True)
class WorkstreamEntry:
    id: str
    path: str
    status: str  # "ok" | "gone" (worktree missing) | "unreadable"
    record: dict[str, Any] | None
    reason: str = ""
    cleanup: dict[str, Any] | None = None  # set once finished, while the checkout is still to be removed
    repo: str = ""
    common_dir: str = ""


@dataclass(frozen=True)
class HostState:
    sessions: tuple[dict[str, Any], ...]
    workstreams: tuple[WorkstreamEntry, ...]
    readings: dict[str, dict[str, Any]] = field(default_factory=dict)


def _read_workstream_retrying(path: str, root: Path | None = None) -> WorkstreamRead | None:
    """A writer that bypasses Fovea may leave a partial file for a moment; retry before calling it unreadable."""
    for attempt in range(READ_RETRIES):
        try:
            return read_workstream(path, root=root)
        except UnreadableRecord:
            if attempt == READ_RETRIES - 1:
                raise
            time.sleep(READ_RETRY_DELAY)
    return None


def load_workstream_entry(entry: dict[str, Any], root: Path | None = None) -> WorkstreamEntry:
    """A pending cleanup falls back to the record saved with it once the worktree's own is gone."""
    ws_id = str(entry.get("id", ""))
    loaded = replace(
        _load_from_worktree(entry, root),
        repo=str(entry.get("repo", "")),
        common_dir=str(entry.get("common_dir", "")),
    )
    cleanup = cleanup_of(entry)
    if cleanup is None:
        return loaded
    if _cleanup_checkout_elsewhere(loaded, cleanup, ws_id):
        loaded = replace(
            loaded,
            path=f"{loaded.path}.replaced-{ws_id}",
            status="gone",
            reason="worktree belongs to another workstream",
        )
    record = loaded.record if loaded.status == "ok" else cleanup["record"]
    return replace(loaded, record=record, cleanup=cleanup)


def _load_from_worktree(entry: dict[str, Any], root: Path | None = None) -> WorkstreamEntry:
    ws_id = str(entry.get("id", ""))
    path = str(entry.get("path", ""))
    if not path or not Path(path).is_dir():
        return WorkstreamEntry(ws_id, path, "gone", None, "worktree is missing")
    try:
        read = _read_workstream_retrying(path, root)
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
            workstreams.append(readable_entry(load_workstream_entry(data, root)))
    return HostState(
        sessions=tuple(readable_session(s) for s in list_sessions(root)), workstreams=tuple(workstreams), readings=list_readings(root)
    )
