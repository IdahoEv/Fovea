"""OpenCode: `opencode session list --format json` as the M1a running and removal check."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Collection, Iterable
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex
from fovea.contracts import StopResult

TOOL = "opencode"
RUNNING = "running"
REMOVED = "removed"
UNKNOWN = "unknown"

# Each lookup by ID is its own process and most of its time is startup.
LOOKUP_WORKERS = 4

Runner = Callable[..., ex.CommandResult]


def env_native_id(env: dict[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return source.get("OPENCODE_SESSION_ID", "").strip()


def _time_of(item: dict[str, Any]) -> float:
    for key in ("updated", "time_updated", "created", "time_created"):
        value = item.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    time = item.get("time")
    if isinstance(time, dict):
        for key in ("updated", "created"):
            if isinstance(time.get(key), (int, float)):
                return float(time[key])
    return 0.0


def _project_sessions(cwd: str, run: Runner, timeout: float) -> list[dict[str, Any]] | None:
    """Top-level sessions of `cwd`'s project, which is every worktree of its repository."""
    try:
        res = run(["opencode", "session", "list", "--format", "json"], cwd=cwd, timeout=timeout)
    except (OSError, TimeoutError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout or "[]")
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    return [item for item in data if isinstance(item, dict) and isinstance(item.get("id"), str)]


def project_native_ids(cwd: str, run: Runner = ex.run, *, timeout: float = 30.0) -> frozenset[str] | None:
    items = _project_sessions(cwd, run, timeout)
    return None if items is None else frozenset(str(item["id"]) for item in items)


def list_sessions(
    cwd: str, run: Runner = ex.run, *, timeout: float = 30.0
) -> list[dict[str, Any]] | None:
    """Sessions OpenCode lists for `cwd` itself, newest first; None if the list can't be read."""
    found = _project_sessions(cwd, run, timeout)
    if found is None:
        return None
    target = str(Path(cwd).resolve())
    items = [
        item for item in found
        if not item.get("directory") or str(Path(str(item["directory"])).resolve()) == target
    ]
    items.sort(key=_time_of, reverse=True)
    return items


def listed_native_ids(
    cwd: str, run: Runner = ex.run, *, timeout: float = 30.0
) -> list[str] | None:
    items = list_sessions(cwd, run, timeout=timeout)
    return None if items is None else [str(item["id"]) for item in items]


def worktree_native_ids(
    worktree: Path, in_worktree: Callable[[str], bool], run: Runner = ex.run, *, timeout: float = 30.0
) -> list[str] | None:
    """Sessions OpenCode lists for any directory of the worktree, newest first; None if unreadable."""
    found = _project_sessions(str(worktree), run, timeout)
    if found is None:
        return None
    mine = [i for i in found if not i.get("directory") or in_worktree(str(i["directory"]))]
    return [str(i["id"]) for i in sorted(mine, key=_time_of, reverse=True)]


def _session_get(native_id: str, run: Runner, timeout: float) -> ex.CommandResult:
    argv = ["opencode", "api", "session.get", "--param", f"sessionID={native_id}"]
    return run(argv, cwd=str(Path.home()), timeout=timeout)


def _not_found(res: ex.CommandResult) -> bool:
    if "session not found" in f"{res.stderr}{res.stdout}".lower():
        return True
    try:
        data = json.loads(res.stdout or "{}")
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("_tag") == "SessionNotFoundError"


def session_exists(native_id: str, run: Runner = ex.run) -> bool | None:
    """Whether OpenCode still has the session, from any directory; None if that can't be told."""
    try:
        res = _session_get(native_id, run, timeout=10)
    except (OSError, TimeoutError, subprocess.TimeoutExpired):
        return None
    if res.returncode == 0:
        return True
    return False if _not_found(res) else None


def sessions_exist(native_ids: Iterable[str], run: Runner = ex.run) -> dict[str, bool | None]:
    # Imported here because it slows the start of every command that never looks a session up.
    from concurrent.futures import ThreadPoolExecutor

    ids = list(native_ids)
    with ThreadPoolExecutor(max_workers=LOOKUP_WORKERS) as pool:
        return dict(zip(ids, pool.map(lambda native_id: session_exists(native_id, run), ids), strict=True))


def parent_native_id(native_id: str, run: Runner = ex.run) -> str | None:
    """The session that spawned this one as a subagent; "" for a top-level session, None when that can't be told."""
    try:
        res = _session_get(native_id, run, timeout=10)
    except (OSError, TimeoutError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout or "{}")
    except ValueError:
        return None
    found = data.get("data", data) if isinstance(data, dict) else None
    if not isinstance(found, dict):
        return None
    return str(found.get("parentID") or "")


def unlisted(native_id: str, cwd: str, listed: Callable[[str], Collection[str] | None]) -> bool:
    """Whether only a lookup by ID can tell that the session is gone: its directory can't be listed from, or
    the list, which holds top-level sessions only, lacks it. A list that can't be read tells nothing."""
    if not Path(cwd).is_dir():
        return True
    ids = listed(cwd)
    return ids is not None and native_id not in ids


def running_state(
    native_id: str,
    cwd: str,
    *,
    caller_native_id: str = "",
    run: Runner = ex.run,
    listed: Callable[[str], Collection[str] | None] | None = None,
    exists: Callable[[str], bool | None] | None = None,
) -> str:
    """A session OpenCode no longer has is `removed`; the calling session is `running`; anything else is
    `unknown` ("can't tell") until herdr's live terminal state is joined."""
    if not cwd:
        return UNKNOWN
    if caller_native_id and native_id == caller_native_id:
        return RUNNING
    if not unlisted(native_id, cwd, listed or (lambda folder: project_native_ids(folder, run))):
        return UNKNOWN
    found = exists(native_id) if exists is not None else session_exists(native_id, run)
    return REMOVED if found is False else UNKNOWN


def stop_session(native_id: str) -> StopResult:
    # OpenCode sessions share one background server; never signal any PID for a single session.
    return StopResult(stopped=False, detail="shared_server")


def schedule_shutdown(native_id: str) -> StopResult:
    # A running OpenCode session cannot delete itself, and its server is shared; the user removes it.
    return StopResult(stopped=False, detail="shared_server")


def resume_argv(native_id: str) -> tuple[str, ...]:
    return ("opencode", "--session", native_id)


def resume_command(native_id: str) -> str:
    return " ".join(resume_argv(native_id))
