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


def read_config(directory: Path) -> dict[str, Any]:
    path = config_file(directory)
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"^\s*//.*$", "", text, flags=re.M)
    try:
        data = json.loads(text) if text.strip() else {}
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
        f"description: {description}\n"
        "---\n\n"
        "<!-- Written by `fovea install`; `fovea uninstall` removes it. -->\n\n"
        f"Read and follow `{source}` step by step, applying the construct map in `{adapter}`. "
        f"`<fovea_root>` is `{clone}`.\n\n"
        "Arguments: $ARGUMENTS\n"
    )
