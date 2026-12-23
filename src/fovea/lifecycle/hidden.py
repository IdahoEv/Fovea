"""Hide Triage List rows without touching work records; a hidden row returns on new activity."""

from __future__ import annotations

from typing import Any

from fovea.lifecycle.context import LifecycleEnv
from fovea.record import write as record_write


def hide(key: str, baseline: dict[str, Any], *, env: LifecycleEnv) -> None:
    record_write.set_hidden(key, {"baseline": baseline}, root=env.state_root, now=env.now())


def unhide(key: str, *, env: LifecycleEnv) -> bool:
    return record_write.clear_hidden(key, root=env.state_root)


def clear_if(key: str, expected: Any, *, env: LifecycleEnv) -> bool:
    return record_write.clear_hidden_if(key, expected, root=env.state_root)
