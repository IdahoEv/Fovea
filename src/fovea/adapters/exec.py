"""Subprocess execution seam for all adapters."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from typing import Any


def env_at(directory: str) -> dict[str, str]:
    """This environment with `PWD` set to `directory`. A child started with only `cwd=` keeps the parent's
    `PWD`, and OpenCode takes its session directory from `PWD`."""
    return {**os.environ, "PWD": directory}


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
) -> CommandResult:
    proc = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        input=input_text,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return CommandResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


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
