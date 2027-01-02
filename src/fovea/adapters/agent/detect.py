"""Identify the calling agent tool and its native session ID from the process environment."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping

from fovea.adapters import exec as ex
from fovea.adapters.agent import claude, codex

SESSION_ENV_VARS: dict[str, tuple[str, ...]] = {
    "claude": ("CLAUDE_CODE_SESSION_ID",),
    "opencode": ("OPENCODE_SESSION_ID",),
    "codex": ("CODEX_THREAD_ID",),
    "agy": ("ANTIGRAVITY_CONVERSATION_ID",),
}

Runner = Callable[..., ex.CommandResult]
Lineage = Callable[[], list[tuple[int, str]]]
_run = ex.run
_TERMINAL_ID = re.compile(r"t[0-9a-z]+")


def terminal_identity(env: Mapping[str, str]) -> tuple[str, str] | None:
    """`(terminal, core_id)` of the herdr terminal the environment names; None unless both are known."""
    terminal = env.get("HC_TERMINAL_ID", "").strip()
    if not _TERMINAL_ID.fullmatch(terminal):
        return None
    try:
        res = _run(["hc", "server", "status"], timeout=5)
        core_id = str(json.loads(res.stdout)["core"]["id"]) if res.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return None
    return (terminal, core_id) if core_id else None


def own_terminal(tool: str, native_id: str, has_process: bool, env: Mapping[str, str]) -> tuple[str, str] | None:
    """The terminal a session may claim as its own. A Claude background worker's environment names whatever
    terminal warmed it, and a Codex session without a process of its own runs in a shared daemon's."""
    if tool == claude.TOOL and claude.is_background(native_id, env):
        return None
    if tool == codex.TOOL and not has_process:
        return None
    return terminal_identity(env)


def process_lineage(pid: int | None = None, run: Runner = ex.run) -> list[tuple[int, str]]:
    """`(pid, command)` of a process and its ancestors, nearest first; empty if `ps` can't be read."""
    try:
        res = run(["ps", "-axo", "pid=,ppid=,comm="], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if res.returncode != 0:
        return []
    table: dict[int, tuple[int, str]] = {}
    for line in res.stdout.splitlines():
        fields = line.split(maxsplit=2)
        if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
            table[int(fields[0])] = (int(fields[1]), fields[2].strip())
    out: list[tuple[int, str]] = []
    current = os.getppid() if pid is None else pid
    while current in table:
        parent, command = table.pop(current)
        out.append((current, command))
        current = parent
    return out


def _nearest_host(claude_pid: str, lineage: list[tuple[int, str]]) -> str:
    for pid, command in lineage:
        name = os.path.basename(command)
        if str(pid) == claude_pid or name == "claude":
            return "claude"
        # Shells run under `opencode-pty`, a daemon that can outlive the server that started it.
        if name in ("opencode", ".opencode", "opencode-pty"):
            return "opencode"
        if name == "codex":
            return "codex"
        if name == "agy":
            return "agy"
    return ""


def marked_tools(env: Mapping[str, str]) -> list[str]:
    """Every agent whose variables are set, with or without a session ID among them."""
    return [
        tool
        for tool, found in (
            ("claude", bool(env.get("CLAUDECODE") or env.get("CLAUDE_CODE_SESSION_ID"))),
            ("opencode", bool(env.get("OPENCODE") or env.get("OPENCODE_SESSION_ID"))),
            ("codex", bool(env.get("CODEX_THREAD_ID"))),
            ("agy", bool(env.get("ANTIGRAVITY_CONVERSATION_ID"))),
        )
        if found
    ]


def calling_tool(env: Mapping[str, str], lineage: Lineage = process_lineage) -> str:
    present = marked_tools(env)
    if len(present) > 1:
        # One agent running inside another inherits its variables, in any direction.
        return _nearest_host(env.get("CLAUDE_PID", ""), lineage())
    return present[0] if present else ""


def native_session_id(tool: str, env: Mapping[str, str]) -> str:
    for var in SESSION_ENV_VARS.get(tool, ()):
        value = env.get(var, "").strip()
        if value:
            return value
    return ""
