"""Collaborators every lifecycle use case receives: telemetry emitter, state root, and clock."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from fovea.record.schema import utc_now
from fovea.telemetry.emitter import DISABLED, Emitter


@dataclass(frozen=True)
class LifecycleEnv:
    emitter: Emitter = DISABLED
    state_root: Path | None = None
    clock: Callable[[], str] = field(default=utc_now)

    def now(self) -> str:
        return self.clock()
