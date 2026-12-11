"""Collaborators every lifecycle use case receives: telemetry emitter, state root, and clock."""

from __future__ import annotations

import json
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


def load_workstream_settings(worktree: Path) -> tuple[dict[str, Any] | None, str, str]:
    ws_path = paths.workstream_path(worktree)
    if not ws_path.is_file():
        return None, "", str(ws_path)
    try:
        read = query.read_workstream(worktree)
    except query.UnreadableRecord as exc:
        return None, f"cannot read workstream file: {exc.reason}", str(ws_path)
    if read is None:
        return None, "", str(ws_path)
    if read.legacy and not read.record.get("id"):
        try:
            raw = json.loads(ws_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return None, f"cannot read workstream file: {exc}", str(ws_path)
        settings = raw.get("settings") if isinstance(raw, dict) else None
    else:
        settings = read.record.get("settings")
    if settings is None:
        return None, "", str(ws_path)
    if not isinstance(settings, dict):
        return None, "workstream 'settings' must be a JSON object", str(ws_path)
    return settings, "", str(ws_path)


def settings_for(
    cwd: str | Path,
    *,
    calling_tool: str = "",
    repo_slug: str = "",
    base_repo_yaml: str | None = None,
    base_repo_file: str = ".fovea/config.yaml (base branch)",
    xdg_config_home: str | Path | None = None,
    worktree: Path | None = None,
) -> SettingsContext:
    """Settings layers for `cwd` resolved without spawning git (safe on the hook hot path)."""
    wt = worktree if worktree is not None else paths.find_worktree_root(cwd)
    if wt is None:
        return load_context(
            worktree=None,
            repo_slug=repo_slug,
            base_repo_yaml=base_repo_yaml,
            base_repo_file=base_repo_file,
            xdg_config_home=xdg_config_home,
            calling_tool=calling_tool,
        )
    gitdir = paths.git_dir(wt)
    repo = repo_slug or (paths.repo_slug(gitdir) if gitdir is not None else "")
    ws_settings, ws_error, ws_file = load_workstream_settings(wt)
    return load_context(
        worktree=wt,
        repo_slug=repo if "/" in repo else "",
        workstream_settings=ws_settings,
        workstream_file=ws_file,
        workstream_error=ws_error,
        base_repo_yaml=base_repo_yaml,
        base_repo_file=base_repo_file,
        xdg_config_home=xdg_config_home,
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
