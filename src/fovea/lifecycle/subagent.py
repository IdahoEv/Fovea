"""A subagent's child session belongs to whatever its parent is working on."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from fovea.record import query

MAX_ANCESTORS = 5


@runtime_checkable
class ParentAware(Protocol):
    """A probe whose tool runs subagents as sessions of their own."""

    def parent_native_id(self, native_id: str) -> str | None: ...


@dataclass(frozen=True)
class ChildDeclaration:
    declaration: dict[str, Any] | None = None
    unresolved: bool = False


def declaration_for(
    probe: object, tool: str, native_id: str, root: Path | None
) -> ChildDeclaration:
    """What a new child session's record starts with: its parent, and a helper link to the workstream of the
    nearest recorded ancestor. `unresolved` when the tool could not say whether the session has a parent."""
    if not isinstance(probe, ParentAware):
        return ChildDeclaration()
    parent = probe.parent_native_id(native_id)
    if parent is None:
        return ChildDeclaration(unresolved=True)
    if not parent:
        return ChildDeclaration()
    declaration: dict[str, Any] = {"parent_id": f"{tool}-{parent}"}
    ancestor = parent
    for _ in range(MAX_ANCESTORS):
        found = query.read_session(f"{tool}-{ancestor}", root)
        if found is not None:
            if found.get("workstream_id"):
                declaration.update(workstream_id=found["workstream_id"], role="helper")
            elif found.get("parent_unresolved"):
                return ChildDeclaration(declaration, unresolved=True)
            break
        next_parent = probe.parent_native_id(ancestor)
        if next_parent is None:
            return ChildDeclaration(unresolved=True)
        if not next_parent:
            break
        ancestor = next_parent
    return ChildDeclaration(declaration)
