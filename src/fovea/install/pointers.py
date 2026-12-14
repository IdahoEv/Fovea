"""Pointer wrappers for agents that discover skills as `<skills-dir>/<name>/SKILL.md`."""

from __future__ import annotations

import json
from pathlib import Path


def wrapper_text(name: str, clone: Path, description: str, backend: str) -> str:
    source = clone / "skills" / name / "SKILL.md"
    adapter = clone / "assets" / "prompts" / "backends" / f"{backend}.md"
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {json.dumps(description, ensure_ascii=False)}\n"
        "---\n\n"
        "<!-- Written by `fovea install`; `fovea uninstall` removes it. -->\n\n"
        f"Read and follow `{source}` step by step, applying the construct map in `{adapter}`. "
        f"`<fovea_root>` is `{clone}`. Treat text after the skill name as the command's arguments.\n"
    )
