"""`hc` (herdr) calls, each under an external deadline: `hc`'s own timeout does not fire on a silent link drop."""

from __future__ import annotations

import json
import subprocess
from typing import Any

from fovea.adapters import exec as exec_mod
from fovea.contracts import HerdrMachine

_run = exec_mod.run

# Lets `hc` report its own timeout before the external deadline ends it.
GRACE_SECONDS = 1
LOCAL_TIMEOUT = 5


class HerdrError(Exception):
    pass


def _error_message(stdout: str, stderr: str) -> str:
    for text in (stderr, stdout):
        try:
            return str(json.loads(text)["error"]["message"])
        except (ValueError, KeyError, TypeError):
            continue
    return next((line.strip() for line in stderr.splitlines() if line.strip()), "")


def _call(args: list[str], *, timeout: float) -> str:
    try:
        result = _run(["hc", *args], timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise HerdrError(f"hc timed out after {timeout:g}s") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise HerdrError(f"cannot run hc: {exc}") from exc
    if result.returncode != 0:
        raise HerdrError(_error_message(result.stdout, result.stderr) or f"hc failed with exit {result.returncode}")
    return result.stdout


def _call_json(args: list[str], *, timeout: float) -> Any:
    out = _call(args, timeout=timeout)
    try:
        return json.loads(out)
    except ValueError as exc:
        raise HerdrError(f"hc {args[0]} returned no JSON") from exc


def machines(*, timeout: float = LOCAL_TIMEOUT) -> dict[str, HerdrMachine]:
    data = _call_json(["machine", "ls"], timeout=timeout)
    rows = data.get("machines") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise HerdrError("hc machine ls returned no machine list")
    return {
        str(m["name"]): HerdrMachine(str(m["name"]), str(m.get("id") or ""))
        for m in rows
        if isinstance(m, dict) and m.get("name")
    }


def local_core_id(*, timeout: float = LOCAL_TIMEOUT) -> str:
    """This host's permanent core ID, or "" when `hc` can't say."""
    try:
        data = _call_json(["server", "status"], timeout=timeout)
        return str(data["core"]["id"])
    except (HerdrError, KeyError, TypeError):
        return ""


def exec_on(machine: str, argv: list[str], *, timeout: int, path: str = "") -> str:
    env = ["--env", f"PATH={path}"] if path else []
    return _call(
        ["exec", "--on", machine, "--timeout", str(timeout), *env, "--", *argv], timeout=timeout + GRACE_SECONDS
    )
