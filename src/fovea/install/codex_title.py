"""Put `thread-id` in Codex's terminal title, which is how a shared-daemon session's terminal is found."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Sequence
from typing import Any

from fovea.install import codex_toml
from fovea.install.codex_toml import Edit
from fovea.install.sandbox import UnusableAllowlistFile

KEY = "tui.terminal_title"
ITEM = "thread-id"
# Codex's own title when unset.
DEFAULT = ["activity", "project-name"]
# Which of the two this install did, as recorded in the manifest.
WHOLE_KEY = "title"
ONE_ITEM = "item"

_LINE = re.compile(r"^([ \t]*terminal_title[ \t]*=[ \t]*)\[[^\]\n]*\]", re.M)
_WHOLE_LINE = re.compile(r"^[ \t]*terminal_title[ \t]*=[^\n]*\n?", re.M)


def _rewrite(text: str, items: list[str]) -> str:
    # Backslashes in a name must reach the file as written, not be read as replacement escapes.
    array = json.dumps(items).replace("\\", "\\\\")
    new = codex_toml.sub_in_tui(text, _LINE, rf"\g<1>{array}")
    if new is None:
        raise UnusableAllowlistFile(f"cannot edit this layout of {KEY}")
    return new


def add(text: str, owned: Sequence[str] = ()) -> Edit:
    data = codex_toml.load(text)
    try:
        return _extended(text, data)
    except UnusableAllowlistFile as exc:
        raise UnusableAllowlistFile(f'{exc}; add "{ITEM}" to {KEY} by hand') from exc


def _extended(text: str, data: dict[str, Any]) -> Edit:
    items = data.get("tui", {}).get("terminal_title")
    expected = copy.deepcopy(data)
    if items is None:
        wanted = [*DEFAULT, ITEM]
        new, created_tui = codex_toml.insert_in_tui(text, f"terminal_title = {json.dumps(wanted)}\n")
        expected.setdefault("tui", {})["terminal_title"] = wanted
        return Edit(codex_toml.verified(new, expected), [WHOLE_KEY], created_tui)
    if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
        raise UnusableAllowlistFile(f"{KEY} is not a list of names")
    if ITEM in items:
        return Edit(text)
    if not items:
        raise UnusableAllowlistFile(f"{KEY} is empty, which turns titles off")
    expected["tui"]["terminal_title"] = [*items, ITEM]
    return Edit(codex_toml.verified(_rewrite(text, [*items, ITEM]), expected), [ONE_ITEM])


def remove(text: str, added: Sequence[str], created_tui: bool) -> Edit:
    """Only `thread-id` goes once the user has changed the items."""
    data = codex_toml.load(text)
    items = data.get("tui", {}).get("terminal_title")
    if not added or not isinstance(items, list) or ITEM not in items:
        return Edit(text)
    expected = copy.deepcopy(data)
    # An empty list turns titles off, so with nothing left the line goes and Codex's default returns.
    if items == [ITEM] or (WHOLE_KEY in added and items == [*DEFAULT, ITEM]):
        new = codex_toml.sub_in_tui(text, _WHOLE_LINE, "", drop_empty=created_tui)
        if new is None:
            raise UnusableAllowlistFile(f"cannot edit this layout of {KEY}")
        expected["tui"].pop("terminal_title")
    else:
        rest = [i for i in items if i != ITEM]
        new = _rewrite(text, rest)
        expected["tui"]["terminal_title"] = rest
    return Edit(codex_toml.verified(new, expected))
