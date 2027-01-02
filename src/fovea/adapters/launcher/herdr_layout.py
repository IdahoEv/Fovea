"""The layout document herdr-core shares with its apps: spaces, each holding tabs of terminals.

A core with no app window shows nothing new on its own, so a launch has to write its tab here.
"""

from __future__ import annotations

import json
import secrets
import subprocess
from collections.abc import Callable
from typing import Any

from fovea.adapters import exec as ex

DOC_NAME = "herdr-app"
ATTEMPTS = 3
TIMEOUT = 10

Runner = Callable[..., ex.CommandResult]
Doc = dict[str, Any]


class LayoutError(Exception):
    pass


def new_id(prefix: str) -> str:
    return prefix + secrets.token_hex(16)


def _call(run: Runner, method: str, params: dict[str, Any]) -> dict[str, Any]:
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    try:
        res = run(["hc", "connect"], input_text=request + "\n", timeout=TIMEOUT)
        reply = json.loads(res.stdout.splitlines()[0])
        if "error" in reply:
            raise LayoutError(str(reply["error"].get("message") or reply["error"]))
        return dict(reply["result"])
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise LayoutError(f"cannot reach the herdr layout: {exc}") from exc


def read(run: Runner) -> tuple[Doc, int]:
    got = _call(run, "doc.get", {"name": DOC_NAME})
    doc = got.get("value") or {"spaces": []}
    if not isinstance(doc, dict) or not isinstance(doc.get("spaces"), list):
        raise LayoutError("the herdr layout has an unknown shape")
    return doc, int(got.get("version") or 0)


def update(run: Runner, change: Callable[[Doc], None]) -> None:
    """Apply `change` to the latest document; the write is refused if an app saved in between."""
    for attempt in range(ATTEMPTS):
        doc, version = read(run)
        change(doc)
        try:
            _call(run, "doc.set", {"name": DOC_NAME, "value": doc, "version": version})
            return
        except LayoutError:
            if attempt == ATTEMPTS - 1:
                raise


def find_space(doc: Doc, name: str, folders: tuple[str, ...]) -> str:
    local = [s for s in doc["spaces"] if isinstance(s, dict) and not s.get("machine")]
    for space in local:
        if space.get("name") == name:
            return str(space.get("id") or "")
    for folder in folders:
        for space in local:
            if space.get("folder") == folder:
                return str(space.get("id") or "")
    return ""


def add_tab(doc: Doc, *, space_id: str, space_name: str, folder: str, tab_id: str, name: str, terminal: str) -> None:
    block = {"id": new_id("p"), "type": "block", "content": {"terminal": terminal}}
    tab = {"id": tab_id, "name": name, "root": {"id": tab_id, "type": "row", "children": [block]}}
    for space in doc["spaces"]:
        if space.get("id") == space_id:
            space.setdefault("tabs", []).append(tab)
            return
    doc["spaces"].append({"id": space_id, "name": space_name, "folder": folder, "tabs": [tab]})


def _holds_only(tab: Any, terminal: str) -> bool:
    children = tab.get("root", {}).get("children") or []
    return len(children) == 1 and children[0].get("content", {}).get("terminal") == terminal


def remove_tab(doc: Doc, terminal: str, *, created_space: str = "") -> None:
    """Drop the terminal's own tab, and its space only when this launch made that space."""
    kept = []
    for space in doc["spaces"]:
        tabs = space.get("tabs") or []
        # Addresses are per core, so another machine's t5 is not this one.
        left = tabs if space.get("machine") else [t for t in tabs if not _holds_only(t, terminal)]
        if len(left) == len(tabs):
            kept.append(space)
        elif left or space.get("id") != created_space:
            kept.append({**space, "tabs": left})
    doc["spaces"] = kept
