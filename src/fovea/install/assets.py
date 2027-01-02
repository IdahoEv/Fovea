"""Locate the Fovea clone and its shipped assets (prompts, skills, agents, data files)."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml


def _is_root(candidate: Path) -> bool:
    return (candidate / ".claude-plugin" / "plugin.json").is_file() and (candidate / "assets").is_dir()


@cache
def clone_root() -> Path:
    """The tree holding Fovea's assets: the clone for a checkout or editable install, else the copy
    the wheel bundles inside the package."""
    here = Path(__file__).resolve()
    for candidate in (*here.parents, here.parent.parent / "_bundle"):
        if _is_root(candidate):
            return candidate
    raise FileNotFoundError("Fovea assets not found; reinstall with `uv tool install <clone>`")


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
    "governor", "pick", "groom", "start", "implement", "discuss", "talk", "iterate",
    "review-cycle", "review-round", "local-review-cycle", "local-review-round",
    "github-review-cycle", "github-review-round", "open-pr", "github-review-comments",
    "sync", "merge", "finalize", "land", "remind", "walkthrough", "handoff",
)
