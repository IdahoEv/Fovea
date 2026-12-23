"""Exclusive write surface for session, workstream, and index records (importable from lifecycle only)."""

from __future__ import annotations

import copy
import json
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fovea.record import paths
from fovea.record.files import atomic_write_json, file_lock, read_json
from fovea.record.locks import with_record_lock, with_session_lock
from fovea.record.migrate import convert_legacy, is_legacy, load_chain, recover_clobbered
from fovea.record.query import (
    cleanup_of,
    list_index,
    read_index,
    read_last_good,
    read_projects,
    read_session,
)
from fovea.record.schema import RecordError, check_schema_version, parse_time, utc_now, validate

Record = dict[str, Any]


def new_workstream_id() -> str:
    return f"ws-{secrets.token_hex(6)}"


def _read_projects_strict(projects_file: Path) -> Record:
    try:
        data = read_json(projects_file)
    except FileNotFoundError:
        return {"schema_version": 0, "projects": {}}
    except (OSError, ValueError) as exc:
        raise RecordError(f"{projects_file}: unreadable projects file: {exc}") from exc
    if not isinstance(data, dict):
        raise RecordError(f"{projects_file}: projects file is not a JSON object")
    check_schema_version(data, "projects")
    return data


def register_project(location: str | Path, root: Path | None = None, now: str | None = None) -> str:
    """Add the git common dir containing `location` to `<state-root>/projects.json` if absent."""
    worktree = paths.find_worktree_root(location)
    if worktree is None:
        return ""
    gitdir = paths.git_dir(worktree)
    if gitdir is None:
        return ""
    common = str(paths.common_dir(gitdir))
    projects_file = paths.projects_path(root)
    if common in read_projects(root).get("projects", {}):
        return common
    with file_lock(projects_file.with_name(projects_file.name + ".lock"), root=root):
        data = _read_projects_strict(projects_file)
        projects = data.setdefault("projects", {})
        if common not in projects:
            projects[common] = {"registered_at": now or utc_now()}
            data["schema_version"] = 0
            atomic_write_json(projects_file, data, root=root)
    return common


def _register_quietly(location: str | Path, root: Path | None, now: str) -> None:
    try:
        register_project(location, root, now)
    except (OSError, RecordError):
        pass


def write_session(record: Record, *, root: Path | None = None, now: str | None = None) -> Record:
    check_schema_version(record, "session")
    stamp = now or utc_now()
    rec = {**record, "updated_at": stamp}
    validate("session", rec)
    atomic_write_json(paths.session_path(rec["id"], root), rec, root=root)
    if isinstance(rec.get("cwd"), str) and rec["cwd"]:
        _register_quietly(rec["cwd"], root, stamp)
    return rec


def update_session(
    session_id: str,
    fn: Callable[[Record | None], Record | None],
    *,
    root: Path | None = None,
    now: str | None = None,
) -> Record | None:
    """Read-modify-write one session record under its per-session lock; `fn` returning None skips the write."""
    with with_session_lock(session_id, root):
        current = read_session(session_id, root)
        if current is not None:
            check_schema_version(current, "session")
        updated = fn(copy.deepcopy(current) if current is not None else None)
        if updated is None:
            return None
        if updated.get("id") != session_id:
            raise RecordError(f"session update changed id {session_id!r} to {updated.get('id')!r}")
        return write_session(updated, root=root, now=now)


def ensure_excluded(worktree: str | Path) -> None:
    gitdir = paths.git_dir(worktree)
    if gitdir is None:
        return
    exclude = paths.info_exclude_path(gitdir)
    existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    lines = {line.strip() for line in existing.splitlines()}
    name = paths.WORKSTREAM_FILENAME
    if name in lines or f"/{name}" in lines:
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8") as fh:
        fh.write(("" if not existing or existing.endswith("\n") else "\n") + f"{name}\n")


def write_index(
    workstream_id: str, worktree: str | Path, *, root: Path | None = None, now: str | None = None,
    repo: str = "", common_dir: str = "",
) -> Record:
    gitdir = paths.git_dir(worktree)
    entry: Record = {
        "schema_version": 0,
        "id": workstream_id,
        "path": str(Path(worktree).resolve()),
        "updated_at": now or utc_now(),
    }
    resolved_repo = paths.repo_slug(gitdir) if gitdir is not None else repo
    if resolved_repo:
        entry["repo"] = resolved_repo
    resolved_common = str(paths.common_dir(gitdir)) if gitdir is not None else common_dir
    if resolved_common:
        entry["common_dir"] = resolved_common
    validate("index", entry)
    atomic_write_json(paths.index_path(workstream_id, root), entry, root=root)
    return entry


def mark_cleanup(workstream_id: str, cleanup: Record, *, root: Path | None = None, now: str | None = None) -> None:
    """Record on the index entry that only the checkout's removal is left."""
    entry = read_index(workstream_id, root)
    if entry is None:
        raise RecordError(f"no index entry for {workstream_id}")
    updated = {**entry, "cleanup": cleanup, "updated_at": now or utc_now()}
    validate("index", updated)
    atomic_write_json(paths.index_path(workstream_id, root), updated)


def clear_cleanup(workstream_id: str, *, root: Path | None = None, now: str | None = None) -> None:
    entry = read_index(workstream_id, root)
    if entry is None or "cleanup" not in entry:
        return
    updated = {k: v for k, v in entry.items() if k != "cleanup"}
    updated["updated_at"] = now or utc_now()
    validate("index", updated)
    atomic_write_json(paths.index_path(workstream_id, root), updated)


def remove_index(workstream_id: str, *, root: Path | None = None) -> None:
    paths.index_path(workstream_id, root).unlink(missing_ok=True)


def _give_up_folder(entry: Record, root: Path | None) -> None:
    """Another workstream now has this folder. A pending cleanup still owes its branch removal, so it keeps
    its entry under a path that is never a checkout."""
    workstream_id = str(entry["id"])
    if not cleanup_of(entry):
        remove_index(workstream_id, root=root)
        return
    moved = {**entry, "path": f"{entry['path']}.replaced-{workstream_id}"}
    atomic_write_json(paths.index_path(workstream_id, root), moved)


def _indexed_id(worktree: Path, branch: str, root: Path | None) -> str:
    """The newest index entry's id for this worktree: a legacy writer that rewrites the record drops its id."""
    path = str(worktree.resolve())
    entries = [
        e
        for e in list_index(root)
        if e.get("path") == path
        and isinstance(e.get("id"), str)
        # A pending cleanup for another branch is a finished workstream whose folder was reused.
        and (cleanup_of(e) or {}).get("branch", branch) == branch
    ]
    return str(max(entries, key=lambda e: str(e.get("updated_at", "")))["id"]) if entries else ""


def _load_for_write(worktree: Path, now: str, new_id: str | None, root: Path | None) -> tuple[Record | None, bool]:
    """Return (v0 record or None, converted_from_legacy). Raises SchemaVersionError on newer records."""
    path = paths.workstream_path(worktree)
    gitdir = paths.git_dir(worktree)
    branch = paths.current_branch(gitdir) if gitdir is not None else ""
    data: Any = None
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RecordError(f"{path}: unreadable workstream record: {exc}") from exc
        if not isinstance(data, dict):
            raise RecordError(f"{path}: workstream record is not a JSON object")
    elif gitdir is not None:
        data = load_chain(gitdir, branch)
    if data is None:
        return None, False
    check_schema_version(data, "workstream")
    if is_legacy(data):
        last_good = read_last_good(worktree, branch, root) if path.is_file() else None
        if last_good is not None:
            converted = convert_legacy(data, branch=branch, now=now, new_id=last_good["id"])
            return recover_clobbered(converted, last_good), True
        ws_id = new_id or _indexed_id(worktree, branch, root) or new_workstream_id()
        return convert_legacy(data, branch=branch, now=now, new_id=ws_id), True
    return data, False


def _write_record_and_last_good(worktree: Path, rec: Record, root: Path | None = None) -> None:
    """Write the last-good copy first: a copy older than the record would undo it on the next recovery.

    If the record write then fails, the copy is dropped so a write the caller saw fail is never recovered.
    """
    last_good = paths.last_good_path(worktree, root)
    atomic_write_json(last_good, rec, root=root)
    try:
        atomic_write_json(paths.workstream_path(worktree), rec)
    except OSError:
        try:
            last_good.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _write_workstream_locked(worktree: Path, record: Record, *, root: Path | None, now: str) -> Record:
    rec = {**record, "updated_at": now}
    validate("workstream", rec)
    ensure_excluded(worktree)
    _write_record_and_last_good(worktree, rec, root)
    path = str(worktree.resolve())
    entry = read_index(rec["id"], root)
    if entry is None or entry.get("path") != path:
        write_index(rec["id"], worktree, root=root, now=now)
    for other in list_index(root):
        if other.get("path") == path and other.get("id") != rec["id"]:
            _give_up_folder(other, root)
    _register_quietly(worktree, root, now)
    return rec


def create_workstream(
    worktree: str | Path,
    record: Record,
    *,
    root: Path | None = None,
    now: str | None = None,
) -> Record:
    wt = Path(worktree)
    stamp = now or utc_now()
    with with_record_lock(wt, root):
        if paths.workstream_path(wt).exists():
            raise RecordError(f"{paths.workstream_path(wt)} already exists")
        return _write_workstream_locked(wt, record, root=root, now=stamp)


def update_workstream(
    worktree: str | Path,
    fn: Callable[[Record], Record | None],
    *,
    root: Path | None = None,
    now: str | None = None,
    new_id: str | None = None,
) -> Record | None:
    """Read-modify-write `.workstream.json` under the worktree lock, converting legacy records on write."""
    wt = Path(worktree)
    stamp = now or utc_now()
    with with_record_lock(wt, root):
        current, _converted = _load_for_write(wt, stamp, new_id, root)
        if current is None:
            raise RecordError(f"no workstream record in {wt}")
        updated = fn(copy.deepcopy(current))
        if updated is None:
            return None
        if updated.get("id") != current.get("id"):
            raise RecordError("a workstream id never changes")
        return _write_workstream_locked(wt, updated, root=root, now=stamp)


def destroy(path: Path, *, before_delete: Callable[[], object] | None) -> None:
    """Delete a record file only after `before_delete` (the required telemetry write) succeeds.

    If `before_delete` raises, the file stays on disk so a retry can log and destroy it.
    """
    if before_delete is not None:
        before_delete()
    path.unlink(missing_ok=True)


def destroy_session(
    session_id: str,
    *,
    before_delete: Callable[[Record], object] | None,
    root: Path | None = None,
) -> Record | None:
    with with_session_lock(session_id, root):
        current = read_session(session_id, root)
        if current is None:
            return None
        check_schema_version(current, "session")
        gate = (lambda: before_delete(current)) if before_delete is not None else None
        destroy(paths.session_path(session_id, root), before_delete=gate)
        return current


def destroy_workstream(
    worktree: str | Path,
    *,
    before_delete: Callable[[Record], object] | None,
    root: Path | None = None,
) -> Record | None:
    wt = Path(worktree)
    with with_record_lock(wt, root):
        current, _ = _load_for_write(wt, utc_now(), None, root)
        if current is None:
            return None

        def gate() -> None:
            if before_delete is not None:
                before_delete(current)
            # Drop the copy while the record still exists, so a failure here leaves close retryable.
            paths.last_good_path(wt, root).unlink(missing_ok=True)

        destroy(paths.workstream_path(wt), before_delete=gate)
        if current.get("id"):
            remove_index(current["id"], root=root)
        return current


PENDING_LAUNCH_TTL_SECONDS = 60


def _read_hidden_strict(path: Path) -> Record:
    try:
        data = read_json(path)
    except FileNotFoundError:
        return {"schema_version": 0, "hidden": {}}
    except (OSError, ValueError) as exc:
        raise RecordError(f"{path}: unreadable hidden-rows file: {exc}") from exc
    if not isinstance(data, dict):
        raise RecordError(f"{path}: hidden-rows file is not a JSON object")
    check_schema_version(data, "hidden")
    hidden = data.get("hidden", {})
    if not isinstance(hidden, dict):
        raise RecordError(f"{path}: hidden-rows file 'hidden' is not an object")
    return {"schema_version": 0, "hidden": dict(hidden)}


def set_hidden(key: str, entry: Record, *, root: Path | None = None, now: str | None = None) -> None:
    if not key:
        raise ValueError("hidden row key must not be empty")
    target = paths.hidden_path(root)
    with file_lock(target.with_name(target.name + ".lock"), root=root):
        data = _read_hidden_strict(target)
        data["hidden"][key] = {**entry, "hidden_at": now or utc_now()}
        atomic_write_json(target, data, root=root)


def clear_hidden(key: str, *, root: Path | None = None) -> bool:
    target = paths.hidden_path(root)
    if not target.exists():
        return False
    with file_lock(target.with_name(target.name + ".lock"), root=root):
        data = _read_hidden_strict(target)
        if key not in data["hidden"]:
            return False
        del data["hidden"][key]
        atomic_write_json(target, data, root=root)
    return True


def clear_hidden_if(key: str, expected: Any, *, root: Path | None = None) -> bool:
    """Clear one hidden row only if its stored entry is still the one a reader saw."""
    target = paths.hidden_path(root)
    if not target.exists():
        return False
    with file_lock(target.with_name(target.name + ".lock"), root=root):
        data = _read_hidden_strict(target)
        if data["hidden"].get(key) != expected:
            return False
        del data["hidden"][key]
        atomic_write_json(target, data, root=root)
    return True


def write_pending_launch(worktree: str | Path, declaration: Record, *, root: Path | None = None) -> Path:
    """Write `<state-root>/worktrees/<hash>/fovea-pending-launch.json` under the worktree lock."""
    for key in ("tool", "created_at", "purpose_source"):
        if not isinstance(declaration.get(key), str) or not declaration[key]:
            raise RecordError(f"pending launch needs {key!r}")
    target = paths.pending_launch_path(worktree, root)
    with with_record_lock(worktree, root):
        atomic_write_json(target, declaration, root=root)
    return target


def _age_seconds(created_at: str, now: str) -> float:
    try:
        return (parse_time(now) - parse_time(created_at)).total_seconds()
    except ValueError:
        return float("inf")


def peek_pending_launch(
    worktree: str | Path, tool: str, *, now: str, root: Path | None = None
) -> Record | None:
    """Return a valid pending launch for `tool` without consuming it; deletes it if expired."""
    return _pending_launch(worktree, tool, now=now, root=root, consume=False)


def take_pending_launch(
    worktree: str | Path, tool: str, *, now: str, root: Path | None = None
) -> Record | None:
    """Atomically read and delete a pending launch for `tool` within its TTL.

    An expired file is deleted without being returned; a file for another tool is left in place.
    """
    return _pending_launch(worktree, tool, now=now, root=root, consume=True)


def _pending_launch(
    worktree: str | Path, tool: str, *, now: str, root: Path | None, consume: bool
) -> Record | None:
    target = paths.pending_launch_path(worktree, root)
    if not target.exists():
        return None
    with with_record_lock(worktree, root):
        try:
            data = read_json(target)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            target.unlink(missing_ok=True)
            return None
        if not isinstance(data, dict):
            target.unlink(missing_ok=True)
            return None
        if _age_seconds(str(data.get("created_at", "")), now) > PENDING_LAUNCH_TTL_SECONDS:
            target.unlink(missing_ok=True)
            return None
        if data.get("tool") != tool:
            return None
        if consume:
            target.unlink(missing_ok=True)
        return data
