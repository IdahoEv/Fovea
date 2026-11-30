"""Collaborators every lifecycle use case receives: telemetry emitter, state root, and clock."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fovea import __version__
from fovea.record import paths, query
from fovea.record.schema import utc_now
from fovea.settings.layers import SettingsContext, load_context
from fovea.settings.resolve import resolve
from fovea.telemetry.emitter import DISABLED, Emitter, TelemetrySink


@dataclass(frozen=True)
class LifecycleEnv:
    emitter: Emitter = DISABLED
    state_root: Path | None = None
    clock: Callable[[], str] = field(default=utc_now)

    def now(self) -> str:
        return self.clock()


SinkFactory = Callable[[Path, Path | None], TelemetrySink]


def settings_for(cwd: str | Path, *, calling_tool: str = "") -> SettingsContext:
    """Settings layers for `cwd` resolved without spawning git (safe on the hook hot path)."""
    worktree = paths.find_worktree_root(cwd)
    if worktree is None:
        return load_context(worktree=None, calling_tool=calling_tool)
    gitdir = paths.git_dir(worktree)
    repo = paths.repo_slug(gitdir) if gitdir is not None else ""
    ws_settings: dict[str, Any] | None = None
    try:
        read = query.read_workstream(worktree)
    except query.UnreadableRecord:
        read = None
    if read is not None and not read.legacy and isinstance(read.record.get("settings"), dict):
        ws_settings = read.record["settings"]
    return load_context(
        worktree=worktree,
        repo_slug=repo if "/" in repo else "",
        workstream_settings=ws_settings,
        workstream_file=str(paths.workstream_path(worktree)),
        calling_tool=calling_tool,
    )


def build_env(cwd: str | Path, *, sink_factory: SinkFactory, producer: str = "fovea") -> LifecycleEnv:
    ctx = settings_for(cwd)
    enabled = resolve("telemetry.enabled", ctx, True) is not False
    pool = str(resolve("telemetry.pool", ctx, "personal"))
    log_path = resolve("telemetry.log_path", ctx, None)
    log_dir = Path(os.path.expanduser(str(log_path))) if log_path else None
    sink = sink_factory(paths.telemetry_dir(), log_dir)
    emitter = Emitter(sink, enabled=enabled, pool=pool, producer=producer, producer_version=__version__)
    return LifecycleEnv(emitter=emitter)
