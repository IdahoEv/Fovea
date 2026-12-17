"""OpenCode: `opencode session list --format json` as the M1a running and removal check."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex
from fovea.contracts import StopResult

TOOL = "opencode"
RUNNING = "running"
REMOVED = "removed"
UNKNOWN = "unknown"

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


def list_sessions(
    cwd: str, run: Runner = ex.run, *, timeout: float = 30.0
) -> list[dict[str, Any]] | None:
    """Sessions OpenCode lists for `cwd`, newest first; None if the list can't be read."""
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
    target = str(Path(cwd).resolve())
    items = [
        item
        for item in data
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and (not item.get("directory") or str(Path(str(item["directory"])).resolve()) == target)
    ]
    items.sort(key=_time_of, reverse=True)
    return items


def listed_native_ids(
    cwd: str, run: Runner = ex.run, *, timeout: float = 30.0
) -> list[str] | None:
    items = list_sessions(cwd, run, timeout=timeout)
    return None if items is None else [str(item["id"]) for item in items]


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


def running_state(
    native_id: str,
    cwd: str,
    *,
    caller_native_id: str = "",
    run: Runner = ex.run,
    listed: Callable[[str], list[str] | None] | None = None,
) -> str:
    """Absent from the list is `removed`; the calling session is `running`; anything else listed is
    `unknown` ("can't tell") until M1b joins herdr's live terminal state. The list is per directory,
    so a session whose directory is gone is looked up by ID instead."""
    if not cwd:
        return UNKNOWN
    if caller_native_id and native_id == caller_native_id:
        return RUNNING
    if not Path(cwd).is_dir():
        return REMOVED if session_exists(native_id, run) is False else UNKNOWN
    ids = listed(cwd) if listed is not None else listed_native_ids(cwd, run)
    if ids is None:
        return UNKNOWN
    # The list holds top-level sessions only, so a subagent's child session is looked up by ID.
    return REMOVED if native_id not in ids and session_exists(native_id, run) is False else UNKNOWN


def stop_session(native_id: str) -> StopResult:
    # OpenCode sessions share one background server; never signal any PID for a single session.
    return StopResult(stopped=False, detail="shared_server")


def schedule_shutdown(native_id: str) -> StopResult:
    # A running OpenCode session cannot delete itself, and its server is shared; the user removes it.
    return StopResult(stopped=False, detail="shared_server")


def resume_command(native_id: str) -> str:
    return f"opencode --session {native_id}"
