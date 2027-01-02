"""The self-deleting shell script a new terminal runs to start an agent as its caller would."""

from __future__ import annotations

import os
import shlex
import tempfile
from collections.abc import Mapping
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.contracts import LaunchSpec

# Only paths and directory roots: the tab must share the caller's state and config, but any
# variable that could hold a credential stays out of the file on disk.
TAB_ENV_KEYS = (
    "PATH",
    "HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "OPENCODE_CONFIG_DIR",
    "FOVEA_STATE_DIR",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
)


def _tab_env_exports(env: Mapping[str, str]) -> str:
    """The tab shell's rc environment differs from the caller's; carry the vars that pick the
    agent's state, config and executable so the TUI and `fovea prompt` use the same roots."""
    return "".join(
        f"export {key}={shlex.quote(env[key])}\n"
        for key in TAB_ENV_KEYS
        if key in env and "\0" not in env[key]
    )


def write(
    spec: LaunchSpec, argv: list[str], env: Mapping[str, str], *, preserve_herdr: bool = False
) -> Path | None:
    try:
        # Owner-only temp file; the script deletes itself before exec, and the launcher deletes
        # it when the launch fails, so exported values never sit in the worktree.
        fd, name = tempfile.mkstemp(prefix="fovea-tab-", suffix=".sh")
        unset_vars = tuple(v for v in ex.CALLER_VARS if not (preserve_herdr and v.startswith("HC_")))
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            # The tab shell has its own environment, which the launcher's stripped one never reaches.
            # Keep HC_* in herdr tabs so the new tab's own terminal identity survives into exec.
            out.write(
                f"#!/bin/sh\n/bin/rm -f -- \"$0\"\nunset {' '.join(unset_vars)}\n{_tab_env_exports(env)}"
                f"cd {shlex.quote(spec.worktree)} || exit 126\nexec {shlex.join(argv)}\n"
            )
        os.chmod(name, 0o700)
    except OSError:
        return None
    return Path(name)
