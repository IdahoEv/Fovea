"""Merge and remove single command handlers in a `hooks.json` the user also edits.

Codex keys a hook's trust on its position, so existing groups are never reordered.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class UnusableHooksFile(Exception):
    pass


def load(path: Path) -> dict[str, Any]:
    """The parsed file, or `{}` when absent; raises when rewriting it could lose the user's content."""
    if path.is_symlink():
        raise UnusableHooksFile("is a symlink")
    return read(path)


def read(path: Path) -> dict[str, Any]:
    """Like `load`, but follows a symlink, for callers that will not write."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8").strip() or "{}")
    except (OSError, ValueError) as exc:
        raise UnusableHooksFile("is not readable JSON") from exc
    if not _well_formed(data):
        raise UnusableHooksFile("has an unexpected structure")
    return dict(data)


def _well_formed(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    hooks = data.get("hooks", {})
    return isinstance(hooks, dict) and all(
        isinstance(groups, list)
        and all(isinstance(g, dict) and isinstance(g.get("hooks", []), list) for g in groups)
        for groups in hooks.values()
    )


def _handlers(data: dict[str, Any], event: str) -> list[Any]:
    return [h for group in data.get("hooks", {}).get(event, []) for h in group.get("hooks", [])]


def _find(data: dict[str, Any], event: str, command: str) -> dict[str, Any] | None:
    return next((h for h in _handlers(data, event) if isinstance(h, dict) and h.get("command") == command), None)


def contains(data: dict[str, Any], event: str, command: str) -> bool:
    return _find(data, event, command) is not None


def add(data: dict[str, Any], event: str, command: str, previous: str | None) -> str:
    """"present", "replaced" (our older command, updated in place) or "added"."""
    if _find(data, event, command) is not None:
        return "present"
    stale = _find(data, event, previous) if previous else None
    if stale is not None:
        stale["command"] = command
        return "replaced"
    group = {"hooks": [{"type": "command", "command": command}]}
    data.setdefault("hooks", {}).setdefault(event, []).append(group)
    return "added"


def remove(data: dict[str, Any], event: str, command: str) -> str:
    """"absent", "removed", or "shifted" when another handler's position changed with it."""
    found = _find(data, event, command)
    if found is None:
        return "absent"
    groups = data["hooks"][event]
    shifted = False
    for index, group in enumerate(groups):
        handlers = group.get("hooks", [])
        position = next((i for i, h in enumerate(handlers) if h is found), None)
        if position is None:
            continue
        del handlers[position]
        shifted = position < len(handlers)
        if not handlers:
            del groups[index]
            shifted = index < len(groups)
        break
    if not groups:
        del data["hooks"][event]
    return "shifted" if shifted else "removed"
