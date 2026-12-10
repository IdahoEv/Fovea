"""Locate the Fovea clone and its shipped assets (prompts, skills, agents, data files)."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml


@cache
def clone_root() -> Path:
    """The Fovea checkout this package runs from (an editable install points into the clone)."""
    here = Path(__file__).resolve()
    for candidate in here.parents:
        if (candidate / ".claude-plugin" / "plugin.json").is_file() and (candidate / "assets").is_dir():
            return candidate
    raise FileNotFoundError("Fovea assets not found; install with `uv tool install --editable <clone>`")


def asset(*parts: str) -> Path:
    return clone_root().joinpath(*parts)


def load_yaml(*parts: str) -> dict[str, Any]:
    data = yaml.safe_load(asset(*parts).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{'/'.join(parts)} must be a mapping")
    return data


def commands() -> dict[str, dict[str, Any]]:
    return {str(k): v for k, v in load_yaml("assets", "data", "commands.yaml").items() if isinstance(v, dict)}


def features() -> dict[str, dict[str, Any]]:
    return {str(k): v for k, v in load_yaml("assets", "data", "features.yaml").items() if isinstance(v, dict)}


def read_prompt(*parts: str) -> str:
    return asset("assets", "prompts", *parts).read_text(encoding="utf-8")


M1A_OPENCODE_COMMANDS = (
    "governor", "pick", "groom", "start", "implement", "discuss", "talk", "local-review-cycle",
    "open-pr", "github-review-comments", "sync", "merge", "finalize", "land", "remind",
)
