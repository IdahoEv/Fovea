"""Issue tracker adapters."""

from __future__ import annotations

from importlib import import_module
from types import ModuleType

_ADAPTERS = ("github", "shortcut")


class TrackerError(Exception):
    pass


class LabelRejected(TrackerError):
    """The provider refused the issue because a label does not exist; nothing was created."""


class Unsupported(TrackerError):
    """The provider cannot list or create; callers report or queue instead."""


def for_provider(name: str) -> ModuleType:
    if name not in _ADAPTERS:
        raise Unsupported(f"provider '{name}' has no tracker adapter")
    return import_module(f"{__name__}.{name}")
