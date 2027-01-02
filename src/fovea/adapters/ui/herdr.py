"""`hc` (herdr) calls, each under an external deadline: `hc`'s own timeout does not fire on a silent link drop."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import PurePath
from typing import Any

from fovea.adapters import exec as exec_mod
from fovea.contracts import HerdrMachine, TerminalFacts

_run = exec_mod.run

# Lets `hc` report its own timeout before the external deadline ends it.
GRACE_SECONDS = 1
LOCAL_TIMEOUT = 5
# `hc exec` rejects a longer timeout outright.
MAX_EXEC_TIMEOUT = 600
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_AGENT_PROGRAMS = {"claude": "claude", "codex": "codex", "agy": "agy", "opencode": "opencode", ".opencode": "opencode"}


class HerdrError(Exception):
    pass


def printable(value: Any) -> Any:
    """Text from another host reaches this terminal, so it keeps no control characters but newline and tab."""
    if isinstance(value, str):
        return _CONTROL.sub("", value)
    if isinstance(value, list):
        return [printable(v) for v in value]
    if isinstance(value, dict):
        return {printable(k): printable(v) for k, v in value.items()}
    return value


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
        why = printable(_error_message(result.stdout, result.stderr))
        raise HerdrError(why or f"hc failed with exit {result.returncode}")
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


def require_core_id(*, timeout: float = LOCAL_TIMEOUT) -> str:
    """This host's permanent core ID; raises with why `hc` can't say."""
    data = _call_json(["server", "status"], timeout=timeout)
    try:
        return str(data["core"]["id"])
    except (KeyError, TypeError) as exc:
        raise HerdrError("hc server status reported no core ID") from exc


def local_core_id(*, timeout: float = LOCAL_TIMEOUT) -> str:
    """This host's permanent core ID, or "" when `hc` can't say."""
    try:
        return require_core_id(timeout=timeout)
    except HerdrError:
        return ""


def _agent_of(argv: tuple[str, ...]) -> str:
    """The agent a foreground command line runs, looking through a `node` wrapper."""
    names = [PurePath(a).name for a in argv[:2]]
    if names[:1] == ["node"]:
        names = names[1:]
    return _AGENT_PROGRAMS.get(names[0], "") if names else ""


def _status(value: Any) -> str:
    return str(value.get("state") or "") if isinstance(value, dict) else ""


def _moment(millis: Any) -> str:
    if not isinstance(millis, int) or millis <= 0:
        return ""
    return datetime.fromtimestamp(millis / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _terminal(data: Any) -> TerminalFacts | None:
    if not isinstance(data, dict) or data.get("state") != "live":
        return None
    foreground = data.get("foreground")
    if not isinstance(foreground, dict) or not isinstance(foreground.get("pid"), int):
        return None
    argv = tuple(str(a) for a in foreground.get("argv") or ())
    at = _moment(data.get("status_ms"))
    records = data.get("records")
    return TerminalFacts(
        terminal=str(data.get("address") or ""),
        tool=_agent_of(argv),
        pid=foreground["pid"],
        argv=argv,
        labels={str(k): str(v) for k, v in (data.get("labels") or {}).items()},
        status=_status(data.get("status")),
        title=str(data.get("title") or ""),
        status_at=at,
        children={str(k): (_status(v), at) for k, v in records.items()} if isinstance(records, dict) else {},
    )


def terminal(address: str, *, timeout: float = LOCAL_TIMEOUT) -> TerminalFacts | None:
    """One of this core's terminals, or None once its program has ended."""
    return _terminal(_call_json(["get", address], timeout=timeout))


def terminals(*, timeout: float = LOCAL_TIMEOUT, unread: set[str] | None = None) -> list[TerminalFacts]:
    """This core's own live terminals. One whose details can't be read is left out and added to `unread`."""
    data = _call_json(["ls"], timeout=timeout)
    rows = data.get("terminals") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise HerdrError("hc ls returned no terminal list")
    found: list[TerminalFacts] = []
    for row in rows:
        address = str(row.get("address") or "") if isinstance(row, dict) else ""
        if not address or "/" in address:
            continue
        try:
            facts = terminal(address, timeout=timeout)
        except HerdrError:
            if unread is not None:
                unread.add(address)
            continue
        if facts is not None:
            found.append(facts)
    return found


def label(terminal: str, labels: dict[str, str], *, timeout: float = LOCAL_TIMEOUT) -> None:
    _call(["label", terminal, *(f"{k}={v}" for k, v in labels.items())], timeout=timeout)


def exec_on(machine: str, argv: list[str], *, timeout: int, path: str = "") -> str:
    env = ["--env", f"PATH={path}"] if path else []
    timeout = min(timeout, MAX_EXEC_TIMEOUT)
    return _call(
        ["exec", "--on", machine, "--timeout", str(timeout), *env, "--", *argv], timeout=timeout + GRACE_SECONDS
    )


def run_on(machine: str, argv: list[str], *, timeout: float = 30) -> str:
    """Start `argv` in a new terminal on that machine and return the address to attach to."""
    flags = ["--on", machine, "--bg", "--rm", "--no-parent", "--json"]
    data = _call_json(["run", *flags, "--", *argv], timeout=timeout)
    address = str(data.get("address") or "") if isinstance(data, dict) else ""
    if not address:
        raise HerdrError("hc run returned no terminal address")
    address = str(printable(address))
    return address if "/" in address else f"{machine}/{address}"
