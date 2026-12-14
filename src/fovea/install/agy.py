"""agy delivery: config location and skill pointer wrapper text."""

from __future__ import annotations

from pathlib import Path

from fovea.install import pointers

BACKEND = "agy"


def config_dir(override: str | None = None) -> Path:
    explicit = (override or "").strip()
    return Path(explicit).expanduser().resolve() if explicit else (Path.home() / ".gemini" / "config").resolve()


def skills_dir(directory: Path) -> Path:
    return directory / "skills"


def wrapper_text(name: str, clone: Path, description: str) -> str:
    return pointers.wrapper_text(name, clone, description, BACKEND)
