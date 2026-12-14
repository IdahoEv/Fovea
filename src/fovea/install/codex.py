"""Codex delivery: config location and skill pointer wrapper text."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from fovea.install import pointers

BACKEND = "codex"


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    explicit = source.get("CODEX_HOME", "").strip()
    return Path(explicit).expanduser().resolve() if explicit else (Path.home() / ".codex").resolve()


def skills_dir(directory: Path) -> Path:
    return directory / "skills"


def wrapper_text(name: str, clone: Path, description: str) -> str:
    return pointers.wrapper_text(name, clone, description, BACKEND)
