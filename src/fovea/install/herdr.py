"""herdr-app delivery: the Triage List panel and statusline mods, copied into the app's `mods/`."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

MODS = ("fovea", "fovea-footer")
FILES = ("mod.json", "main.js")
SHARED = (("fovea", "triage-panel.js"),)


def config_dir(env: Mapping[str, str] | None = None) -> Path | None:
    """The app's folder, or None where herdr-app has never run."""
    source = os.environ if env is None else env
    custom = source.get("HERDR_APP_HOME", "").strip()
    directory = Path(custom).expanduser() if custom else Path.home() / ".config" / "herdr-app"
    return directory.resolve() if directory.is_dir() else None


def mod_files(clone: Path, directory: Path) -> list[tuple[Path, str]]:
    sources = [(mod, clone / "assets" / "herdr" / mod / name) for mod in MODS for name in FILES]
    sources += [(mod, clone / "assets" / "js" / name) for mod, name in SHARED]
    return [(directory / "mods" / mod / source.name, source.read_text(encoding="utf-8")) for mod, source in sources]
