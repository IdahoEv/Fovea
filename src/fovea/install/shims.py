"""Keep hot-path entry points off version-manager shims: each nested `#!` exec leaks wired kernel
memory on macOS (pyenv/pyenv#3674) and a pyenv shim costs ~120 ms per call."""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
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


def installed_search_path(env: Mapping[str, str]) -> str:
    """PATH without the active virtualenv, so `uv run` finds the installed tool, not a worktree's .venv."""
    venv = env.get("VIRTUAL_ENV", "")
    skip = {str(Path(venv) / "bin")} if venv else set()
    return os.pathsep.join(d for d in env.get("PATH", "").split(os.pathsep) if d and d.rstrip("/") not in skip)


def interpreter_of(script: str, search_path: str) -> str | None:
    try:
        with open(script, "rb") as fh:
            first = fh.readline(512).decode("utf-8", "replace")
    except OSError:
        return None
    words = first.removeprefix("#!").split() if first.startswith("#!") else []
    if not words:
        return None
    if Path(words[0]).name == "env" and len(words) > 1:
        return shutil.which(words[-1], path=search_path)
    return words[0]


def _is_direct_python(interpreter: str) -> bool:
    path = Path(interpreter)
    return path.is_absolute() and path.name.startswith("python") and not is_shim(interpreter)


def wm_interpreter(search_path: str, fallback: str) -> tuple[str, str]:
    """(interpreter for the wm shim, warning or ""): `fovea`'s own interpreter, so wm tracks the installed tool."""
    fovea = shutil.which("fovea", path=search_path)
    if not fovea:
        return fallback, _with_space_warning(
            fallback,
            f"`fovea` is not on PATH; the wm shim uses {fallback} until you rerun `fovea install`",
        )
    interpreter = interpreter_of(fovea, search_path)
    if interpreter and _is_direct_python(interpreter) and not is_shim(fovea):
        return interpreter, ""
    return fallback, _with_space_warning(
        fallback, f"{fovea} does not start a Python directly; the wm shim uses {fallback}"
    )


def _with_space_warning(interpreter: str, warning: str) -> str:
    # A #! line cannot quote its interpreter, so a path with spaces makes wm unrunnable.
    if any(ch.isspace() for ch in interpreter):
        return f"{warning}; that path contains whitespace, so `wm` will not run: use `fovea worktree` instead"
    return warning


def shim_warnings(search_path: str, clone: Path) -> list[str]:
    fix = f"fix: `uv tool install --editable {clone}` and put ~/.local/bin ahead of shim directories on PATH"
    warnings: list[str] = []
    for name in ENTRY_POINTS:
        resolved = shutil.which(name, path=search_path)
        if not resolved:
            continue
        interpreter = interpreter_of(resolved, search_path) or ""
        shimmed = resolved if is_shim(resolved) else interpreter if is_shim(interpreter) else ""
        if shimmed:
            warnings.append(f"{name} runs through a version-manager shim ({shimmed}); {fix}")
    return warnings
