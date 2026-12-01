"""Identify the calling agent tool and its native session ID from the process environment."""

from __future__ import annotations

from collections.abc import Mapping

SESSION_ENV_VARS: dict[str, tuple[str, ...]] = {
    "claude": ("CLAUDE_CODE_SESSION_ID",),
    "opencode": ("OPENCODE_SESSION_ID",),
}


def calling_tool(env: Mapping[str, str]) -> str:
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_SESSION_ID"):
        return "claude"
    if env.get("OPENCODE") or env.get("OPENCODE_SESSION_ID"):
        return "opencode"
    return ""


def native_session_id(tool: str, env: Mapping[str, str]) -> str:
    for var in SESSION_ENV_VARS.get(tool, ()):
        value = env.get(var, "").strip()
        if value:
            return value
    return ""
