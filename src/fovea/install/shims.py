"""Keep hot-path entry points off version-manager shims: each nested `#!` exec leaks wired kernel
memory on macOS (pyenv/pyenv#3674) and a pyenv shim costs ~120 ms per call."""

from __future__ import annotations

import shutil
from pathlib import Path

ENTRY_POINTS = ("fovea", "fovea-hook")


def wm_text(interpreter: str) -> str:
    return (
        f"#!{interpreter}\n"
        "import sys\n"
        "from fovea.cli import main\n"
        'sys.exit(main(["worktree", *sys.argv[1:]]))\n'
    )


def is_shim(path: str) -> bool:
    return "shims" in Path(path).parts


def shim_warnings(search_path: str, interpreter: str, clone: Path) -> list[str]:
    fix = f"fix: `uv tool install --editable {clone}` and put ~/.local/bin ahead of shim directories on PATH"
    found = [(name, shutil.which(name, path=search_path)) for name in ENTRY_POINTS]
    found.append(("the Python interpreter", interpreter))
    return [
        f"{name} runs through a version-manager shim ({resolved}); {fix}"
        for name, resolved in found
        if resolved and is_shim(resolved)
    ]
