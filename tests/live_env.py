"""Isolated environments and runners for the `live` contract tests against real `claude` and `opencode`."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest

from conftest import AGENT_ENV_VARS
from fovea.adapters import exec as ex

Runner = Callable[..., ex.CommandResult]

# Auth and provider switches survive the CLAUDE_CODE_* strip, or token/cloud-provider users would skip as unauthenticated.
CLAUDE_AUTH_VAR = re.compile(r"CLAUDE_CODE_(OAUTH_TOKEN|USE_\w+|SKIP_\w+_AUTH)")


def require_binary(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.skip(f"`{name}` is not on PATH")
    return path


def _base_env() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if k not in AGENT_ENV_VARS and (CLAUDE_AUTH_VAR.fullmatch(k) or not k.startswith("CLAUDE_CODE_"))
    }


def claude_env(config_dir: Path, trusted: Iterable[Path]) -> dict[str, str]:
    """A fresh `CLAUDE_CONFIG_DIR` with onboarding done and `trusted` dirs past the trust dialog, which
    `claude --bg` otherwise refuses to start without."""
    config_dir.mkdir(parents=True, exist_ok=True)
    projects = {str(p): {"hasTrustDialogAccepted": True} for d in trusted for p in {d, d.resolve()}}
    state = {"hasCompletedOnboarding": True, "projects": projects}
    (config_dir / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
    return {**_base_env(), "CLAUDE_CONFIG_DIR": str(config_dir)}


def require_claude_auth(env: dict[str, str]) -> None:
    res = ex.run(["claude", "auth", "status", "--json"], env=env, timeout=30)
    try:
        logged_in = res.returncode == 0 and bool(json.loads(res.stdout).get("loggedIn"))
    except ValueError:
        logged_in = False
    if not logged_in:
        pytest.skip("`claude` is not authenticated under an isolated CLAUDE_CONFIG_DIR")


def opencode_env(root: Path) -> dict[str, str]:
    # An inherited OPENCODE_CONFIG_DIR would pull the user's real OpenCode config into the isolated run.
    env = {k: v for k, v in _base_env().items() if k != "OPENCODE_CONFIG_DIR"}
    for kind in ("data", "config", "state", "cache"):
        (root / kind).mkdir(parents=True, exist_ok=True)
        env[f"XDG_{kind.upper()}_HOME"] = str(root / kind)
    return env


def runner(env: dict[str, str], extra_args: tuple[str, ...] = ()) -> Runner:
    """`ex.run` under `env`, with `extra_args` appended: OpenCode's `--standalone` keeps it off the shared
    background service, which would read the user's real data instead of the isolated dirs."""

    def run(argv: list[str], **kwargs: Any) -> ex.CommandResult:
        merged = {**env, **(kwargs.pop("env", None) or {})}
        return ex.run([*argv, *extra_args], env=merged, **kwargs)

    return run
