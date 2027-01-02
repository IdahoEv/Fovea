"""Subprocess execution seam for all adapters."""

from __future__ import annotations

import json
import os
import signal
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# These identify the calling session and terminal, which a launched agent must not take as its own.
CALLER_VARS = (
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_PID",
    "OPENCODE",
    "OPENCODE_SESSION_ID",
    "CODEX_THREAD_ID",
    "ANTIGRAVITY_CONVERSATION_ID",
    "HC_TERMINAL_ID",
    "HC_SCOPE",
)


def env_at(
    directory: str, source: Mapping[str, str] | None = None, *, keep_terminal: bool = False
) -> dict[str, str]:
    """A launched agent's environment. A child started with only `cwd=` keeps the parent's `PWD`, and
    OpenCode takes its session directory from `PWD`. `keep_terminal` is for an agent that takes over
    this terminal, so its identity is still true."""
    base = os.environ if source is None else source
    dropped = {v for v in CALLER_VARS if not (keep_terminal and v.startswith("HC_"))}
    return {**{k: v for k, v in base.items() if k not in dropped}, "PWD": directory}


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


def run(
    argv: list[str],
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    timeout: float | None = None,
    errors: str | None = None,
) -> CommandResult:
    proc = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        input=input_text,
        text=True,
        errors=errors,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return CommandResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def interactive(argv: list[str], *, cwd: str | None = None) -> int:
    """Hand this terminal to `argv` until it exits."""
    env = env_at(cwd or os.getcwd(), keep_terminal=True)
    with subprocess.Popen(argv, cwd=cwd, env=env) as child:
        # Ctrl-C belongs to the program on screen. Ignored only after the start, which a child inherits.
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            return child.wait()
        finally:
            signal.signal(signal.SIGINT, previous)


def run_json(
    argv: list[str],
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> Any:
    res = run(argv, cwd=cwd, env=env, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"command failed with exit {res.returncode}: {argv}")
    return json.loads(res.stdout)
