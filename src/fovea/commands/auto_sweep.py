"""Trigger the session sweep from a panel/list refresh, at most once per interval."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from fovea.commands.settings_resolver import SettingsResolver
from fovea.record import paths
from fovea.record.files import atomic_write_json, file_lock, read_json
from fovea.settings.resolve import resolve

# Seconds between automatic sweeps; `sessions.sweep_interval` overrides it per layer.
DEFAULT_INTERVAL_SECONDS = 900

# Module attribute so tests can replace the detached spawn.
Popen = subprocess.Popen


def _interval(resolver: SettingsResolver) -> int:
    ctx = resolver.display(".")
    if ctx is None:
        return DEFAULT_INTERVAL_SECONDS
    try:
        return max(1, int(resolve("sessions.sweep_interval", ctx, DEFAULT_INTERVAL_SECONDS) or 0))
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_SECONDS


def _due(marker: Path, now: float, interval: int) -> bool:
    try:
        last = read_json(marker).get("last_run")
    except (OSError, ValueError, AttributeError):
        return True
    return not isinstance(last, (int, float)) or now - float(last) >= interval


def _spawn(command: list[str], log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log:
        Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)


def maybe_trigger(resolver: SettingsResolver, *, clock: Callable[[], float] | None = None) -> bool:
    """Fire a detached sweep when the interval elapsed. The marker is advanced under its lock
    before the spawn, so concurrent views never double-trigger; a failed spawn is retried
    no sooner than the next interval."""
    now = (clock or time.time)()
    interval = _interval(resolver)
    marker = paths.sweep_marker_path()
    with file_lock(marker.with_name(marker.name + ".lock")):
        if not _due(marker, now, interval):
            return False
        atomic_write_json(marker, {"last_run": now})
    _spawn([sys.executable, "-m", "fovea.cli", "session", "sweep"], marker.parent / "sweep.log")
    return True
