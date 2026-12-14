"""Issue tracker adapters."""

from __future__ import annotations

from types import ModuleType


class TrackerError(Exception):
    pass


class Unsupported(TrackerError):
    """The provider cannot list or create; callers report or queue instead."""


def for_provider(name: str) -> ModuleType:
    if name != "github":
        raise Unsupported(f"provider '{name}' cannot list or create issues")
    from fovea.adapters.tracker import github

    return github
