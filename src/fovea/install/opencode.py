"""OpenCode delivery: config location, delegation readiness, and wrapper text."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

WORKFLOW_MANAGER = "workflow-manager"
MIN_SUBAGENT_DEPTH = 2
WORKFLOW_MANAGER_CONFIG: dict[str, Any] = {
    "description": "Runs Fovea workflow procedures that fan out to fresh subagents (review-cycle manager, "
    "delegated repair rounds).",
    "mode": "all",
    "permissions": [{"action": "subagent", "resource": "*", "effect": "allow"}],
}


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    explicit = source.get("OPENCODE_CONFIG_DIR", "").strip()
    if explicit:
        return Path(explicit)
    xdg = source.get("XDG_CONFIG_HOME", "").strip()
    return (Path(xdg) if xdg else Path.home() / ".config") / "opencode"


def config_file(directory: Path) -> Path:
    jsonc = directory / "opencode.jsonc"
    return jsonc if jsonc.is_file() and not (directory / "opencode.json").is_file() else directory / "opencode.json"


def has_comments(text: str) -> bool:
    return bool(re.search(r"^\s*//|/\*", text, re.M))


def strip_jsonc(text: str) -> str | None:
    """Drop `//` and `/* */` comments outside strings; None when a block comment is unterminated."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                return None
            out.append(" ")
            i = end + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def strip_trailing_commas(text: str) -> str:
    """Drop commas outside strings whose next non-whitespace character closes a container."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def read_config(directory: Path) -> dict[str, Any]:
    path = config_file(directory)
    if not path.is_file():
        return {}
    text = strip_jsonc(path.read_text(encoding="utf-8"))
    if text is None:
        return {}
    try:
        data = json.loads(strip_trailing_commas(text)) if text.strip() else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _agents(config: Mapping[str, Any]) -> dict[str, Any]:
    for key in ("agents", "agent"):
        value = config.get(key)
        if isinstance(value, dict):
            return value
    return {}


def delegation_gaps(config: Mapping[str, Any]) -> list[str]:
    """What is missing for nested subagents (review fan-out) on OpenCode."""
    gaps: list[str] = []
    experimental = config.get("experimental") if isinstance(config.get("experimental"), dict) else {}
    assert isinstance(experimental, dict)
    depth = experimental.get("subagent_depth")
    if not isinstance(depth, int) or depth < MIN_SUBAGENT_DEPTH:
        gaps.append(f"experimental.subagent_depth >= {MIN_SUBAGENT_DEPTH} (found {depth!r})")
    if WORKFLOW_MANAGER not in _agents(config):
        gaps.append(f"the {WORKFLOW_MANAGER} agent")
    return gaps


def wrapper_text(name: str, clone: Path, description: str) -> str:
    source = clone / "skills" / name / "SKILL.md"
    adapter = clone / "assets" / "prompts" / "backends" / "opencode.md"
    return (
        "---\n"
        f"description: {json.dumps(description, ensure_ascii=False)}\n"
        "---\n\n"
        "<!-- Written by `fovea install`; `fovea uninstall` removes it. -->\n\n"
        f"Read and follow `{source}` step by step, applying the run protocol and construct map in `{adapter}`. "
        f"`<fovea_root>` is `{clone}`.\n\n"
        "Arguments: $ARGUMENTS\n"
    )
