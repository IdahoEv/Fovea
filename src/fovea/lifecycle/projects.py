"""Known-project registration: every `fovea` command and hook records the repo it runs in."""

from __future__ import annotations

from pathlib import Path

from fovea.lifecycle.context import LifecycleEnv
from fovea.record import write
from fovea.record.schema import RecordError


def register_quietly(location: str | Path, env: LifecycleEnv) -> str:
    """The repo's git common dir, added to `projects.json` if new; "" outside a repo or when the file can't
    be written, since a missed registration must never fail the command that triggered it."""
    try:
        return write.register_project(location, env.state_root, env.now())
    except (OSError, ValueError, RecordError):
        return ""
