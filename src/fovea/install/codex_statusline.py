"""Select Fovea as Codex's statusline provider in `config.toml`.

Edits preserve the user's other content; rollback removes only what install added."""

from __future__ import annotations

import copy
import json
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from fovea.install.sandbox import UnusableAllowlistFile

KEY = "tui.status_line_provider"
SERVER = "server"
PROVIDER = "provider"
SELECTION = {"server": "fovea", "tool": "statusline"}
# Codex hands an MCP server only a few variables; these relocate what Fovea reads.
_SPEC = {
    "command": "fovea",
    "args": ["statusline", "--tool", "codex"],
    "env_vars": ["FOVEA_STATE_DIR", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "CODEX_HOME"],
}
_SERVER_BLOCK = "[mcp_servers.fovea]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in _SPEC.items())
_SELECTION_LINE = 'status_line_provider = { server = "fovea", tool = "statusline" }\n'

_TUI_HEADER = re.compile(r"^[ \t]*\[[ \t]*tui[ \t]*\][^\n]*\n?", re.M)
_HEADER = re.compile(r"^[ \t]*\[", re.M)
_TRAILING_NOTES = re.compile(r"(?:^[ \t]*#[^\n]*\n?(?:^[ \t]*(?:#[^\n]*)?\n)*)\Z", re.M)
_SELECTION_KEY = re.compile(r"^[ \t]*status_line_provider[ \t]*=[^\n]*\n?", re.M)


@dataclass(frozen=True)
class Edit:
    text: str
    added: list[str] = field(default_factory=list)
    created_tui: bool = False
    kept: list[str] = field(default_factory=list)


def _load(text: str) -> dict[str, Any]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise UnusableAllowlistFile("not valid TOML") from exc
    servers = data.get("mcp_servers", {})
    if not isinstance(data.get("tui", {}), dict) or not isinstance(servers, dict):
        raise UnusableAllowlistFile("unexpected structure")
    return data


def _current(data: dict[str, Any]) -> tuple[Any, Any]:
    server = data.get("mcp_servers", {}).get("fovea")
    return server, data.get("tui", {}).get("status_line_provider")


def _verified(new: str, expected: dict[str, Any]) -> str:
    """A text edit that means anything but the intended change is not written."""
    try:
        data = tomllib.loads(new)
    except tomllib.TOMLDecodeError as exc:
        raise UnusableAllowlistFile("cannot edit this layout") from exc
    if _pruned(data) != _pruned(expected):
        raise UnusableAllowlistFile("cannot edit this layout")
    return new


def _pruned(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if not (k in ("tui", "mcp_servers") and v == {})}


def _append(text: str, block: str) -> str:
    if not text:
        return block
    return text + ("" if text.endswith("\n") else "\n") + "\n" + block


def add(text: str, owned: Sequence[str] = ()) -> Edit:
    """Raises rather than replacing a provider or `fovea` server the user chose."""
    data = _load(text)
    server, selection = _current(data)
    if server is not None and SERVER not in owned and server != _SPEC:
        raise UnusableAllowlistFile("mcp_servers.fovea is already defined")
    if selection is not None and selection != SELECTION:
        raise UnusableAllowlistFile(f"{KEY} is already set")
    added: list[str] = []
    created_tui = False
    expected = copy.deepcopy(data)
    new = text
    if selection is None:
        header = _TUI_HEADER.search(new)
        if header:
            gap = "" if header.group().endswith("\n") else "\n"
            new = new[: header.end()] + gap + _SELECTION_LINE + new[header.end() :]
        else:
            new = _append(new, "[tui]\n" + _SELECTION_LINE)
            created_tui = True
        expected.setdefault("tui", {})["status_line_provider"] = SELECTION
        added.append(PROVIDER)
    if server is None:
        new = _append(new, _SERVER_BLOCK)
        expected.setdefault("mcp_servers", {})["fovea"] = _SPEC
        added.append(SERVER)
    return Edit(_verified(new, expected), added, created_tui) if added else Edit(text)


def _cut_tables(text: str, name: str) -> str:
    """Drop `[name]` and its subtables, each through the next header."""
    own = re.compile(r"^[ \t]*\[[ \t]*" + re.escape(name) + r"(?:[ \t]*\]|\.)[^\n]*\n?", re.M)
    while match := own.search(text):
        following = _HEADER.search(text, match.end())
        end = following.start() if following else len(text)
        # Comments just above the next header belong to it, not to the table being cut.
        notes = _TRAILING_NOTES.search(text[match.end() : end])
        head = text[: match.start()].rstrip("\n")
        tail = text[match.end() + notes.start() if notes else end :].lstrip("\n")
        text = (head + "\n" if head else "") + ("\n" if head and tail else "") + tail
    return text


def _cut_selection(text: str, created_tui: bool) -> str:
    header = _TUI_HEADER.search(text)
    if header is None:
        return _cut_tables(text, "tui.status_line_provider")
    following = _HEADER.search(text, header.end())
    end = following.start() if following else len(text)
    body, count = _SELECTION_KEY.subn("", text[header.end() : end])
    if not count:
        return _cut_tables(text, "tui.status_line_provider")
    if created_tui and not body.strip():
        head, tail = text[: header.start()].rstrip("\n"), text[end:]
        return (head + "\n" if head else "") + ("\n" if head and tail else "") + tail
    return text[: header.end()] + body + text[end:]


def remove(text: str, added: Sequence[str], created_tui: bool) -> Edit:
    """Parts changed since install stay, and are named in `kept`."""
    data = _load(text)
    server, selection = _current(data)
    expected = copy.deepcopy(data)
    kept: list[str] = []
    new = text
    if PROVIDER in added and selection is not None:
        if selection == SELECTION:
            new = _cut_selection(new, created_tui)
            expected["tui"].pop("status_line_provider")
        else:
            kept.append(KEY)
    if SERVER in added and server is not None:
        # Codex adds per-tool settings under the server; only the launch settings show a user's edit.
        if all(server.get(k) == v for k, v in _SPEC.items()):
            new = _cut_tables(new, "mcp_servers.fovea")
            expected["mcp_servers"].pop("fovea")
        else:
            kept.append("mcp_servers.fovea")
    return Edit(_verified(new, expected), kept=kept)
