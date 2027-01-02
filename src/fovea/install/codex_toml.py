"""Text edits to Codex's `config.toml` that keep everything the user wrote."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from typing import Any

from fovea.install.sandbox import UnusableAllowlistFile

_TUI_HEADER = re.compile(r"^[ \t]*\[[ \t]*tui[ \t]*\][^\n]*\n?", re.M)
HEADER = re.compile(r"^[ \t]*\[", re.M)


@dataclass(frozen=True)
class Edit:
    text: str
    added: list[str] = field(default_factory=list)
    created_tui: bool = False
    kept: list[str] = field(default_factory=list)


def load(text: str) -> dict[str, Any]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise UnusableAllowlistFile("not valid TOML") from exc
    if not isinstance(data.get("tui", {}), dict) or not isinstance(data.get("mcp_servers", {}), dict):
        raise UnusableAllowlistFile("unexpected structure")
    return data


def _pruned(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if not (k in ("tui", "mcp_servers") and v == {})}


def verified(new: str, expected: dict[str, Any]) -> str:
    """A text edit that means anything but the intended change is not written."""
    try:
        data = tomllib.loads(new)
    except tomllib.TOMLDecodeError as exc:
        raise UnusableAllowlistFile("cannot edit this layout") from exc
    if _pruned(data) != _pruned(expected):
        raise UnusableAllowlistFile("cannot edit this layout")
    return new


def append(text: str, block: str) -> str:
    if not text:
        return block
    return text + ("" if text.endswith("\n") else "\n") + "\n" + block


def insert_in_tui(text: str, line: str) -> tuple[str, bool]:
    """`line` first under `[tui]`, and whether that table had to be created."""
    header = _TUI_HEADER.search(text)
    if header is None:
        return append(text, "[tui]\n" + line), True
    gap = "" if header.group().endswith("\n") else "\n"
    return text[: header.end()] + gap + line + text[header.end() :], False


def sub_in_tui(text: str, pattern: re.Pattern[str], replacement: str, *, drop_empty: bool = False) -> str | None:
    """Substitute within `[tui]`'s own lines; None when there is no such header or match. With `drop_empty`,
    a table left blank goes too."""
    header = _TUI_HEADER.search(text)
    if header is None:
        return None
    following = HEADER.search(text, header.end())
    end = following.start() if following else len(text)
    body, count = pattern.subn(replacement, text[header.end() : end])
    if not count:
        return None
    if drop_empty and not body.strip():
        head, tail = text[: header.start()].rstrip("\n"), text[end:]
        return (head + "\n" if head else "") + ("\n" if head and tail else "") + tail
    return text[: header.end()] + body + text[end:]
