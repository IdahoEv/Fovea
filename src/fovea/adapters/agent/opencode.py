"""OpenCode: `opencode session list --format json` as the M1a running and removal check."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex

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


def list_sessions(cwd: str, run: Runner = ex.run) -> list[dict[str, Any]] | None:
    """Sessions OpenCode lists for `cwd`, newest first; None if the list can't be read."""
    try:
        res = run(["opencode", "session", "list", "--format", "json"], cwd=cwd, timeout=30)
    except (OSError, TimeoutError):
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


def listed_native_ids(cwd: str, run: Runner = ex.run) -> list[str] | None:
    items = list_sessions(cwd, run)
    return None if items is None else [str(item["id"]) for item in items]


def running_state(
    native_id: str,
    cwd: str,
    *,
    caller_native_id: str = "",
    run: Runner = ex.run,
    listed: Callable[[str], list[str] | None] | None = None,
) -> str:
    """Absent from the list is `removed`; the calling session is `running`; anything else listed is
    `unknown` ("can't tell") until M1b joins herdr's live terminal state."""
    if not cwd:
        return UNKNOWN
    ids = listed(cwd) if listed is not None else listed_native_ids(cwd, run)
    if ids is None:
        return UNKNOWN
    if native_id not in ids:
        return REMOVED
    if caller_native_id and native_id == caller_native_id:
        return RUNNING
    return UNKNOWN


def resume_command(native_id: str) -> str:
    return f"opencode --session {native_id}"
