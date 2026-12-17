"""A subagent's child session belongs to whatever its parent is working on."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from fovea.record import query

MAX_ANCESTORS = 5


@runtime_checkable
class ParentAware(Protocol):
    """A probe whose tool runs subagents as sessions of their own."""

    def parent_native_id(self, native_id: str) -> str: ...


def declaration_for(probe: object, tool: str, native_id: str, root: Path | None) -> dict[str, Any] | None:
    """What a new child session's record starts with: its parent, and a helper link to the workstream of the
    nearest recorded ancestor. None when the session has no parent."""
    if not isinstance(probe, ParentAware):
        return None
    parent = probe.parent_native_id(native_id)
    if not parent:
        return None
    declaration: dict[str, Any] = {"parent_id": f"{tool}-{parent}"}
    ancestor = parent
    for _ in range(MAX_ANCESTORS):
        found = query.read_session(f"{tool}-{ancestor}", root)
        if found is not None:
            if found.get("workstream_id"):
                declaration.update(workstream_id=found["workstream_id"], role="helper")
            break
        ancestor = probe.parent_native_id(ancestor)
        if not ancestor:
            break
    return declaration
