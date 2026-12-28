"""Headless launch command for each agent CLI, with and without its read-only controls."""

from __future__ import annotations

import json
from pathlib import Path

SCHEMA = Path(__file__).with_name("findings.schema.json")

MODELS = {
    "claude": "haiku",
    "codex": "gpt-6-luna",
    "opencode": "opencode-go/deepseek-v4.1-flash",
    "agy": "gemini-4-carbon-low",
}

_DENY_ALL_BUT_READING = [
    {"action": "*", "resource": "*", "effect": "deny"},
    {"action": "read", "resource": "*", "effect": "allow"},
    {"action": "glob", "resource": "*", "effect": "allow"},
    {"action": "grep", "resource": "*", "effect": "allow"},
]


def claude(prompt: str, model: str, locked: bool) -> tuple[list[str], dict[str, str]]:
    argv = ["claude", "-p", prompt, "--model", model, "--no-session-persistence", "--output-format", "json"]
    if locked:
        argv += ["--tools", "Read,Grep,Glob", "--strict-mcp-config", "--json-schema", SCHEMA.read_text()]
    return argv, {}


def codex(prompt: str, model: str, locked: bool) -> tuple[list[str], dict[str, str]]:
    argv = ["codex", "exec", "-m", model, "--effort", "low", "--ephemeral"]
    if locked:
        argv += ["-s", "read-only", "--output-schema", str(SCHEMA)]
    return [*argv, prompt], {}


def opencode(prompt: str, model: str, locked: bool) -> tuple[list[str], dict[str, str]]:
    argv = ["opencode", "run", "--standalone", "-m", model]
    env: dict[str, str] = {}
    if locked:
        argv += ["--agent", "fovea-reviewer"]
        agent = {"mode": "primary", "permissions": _DENY_ALL_BUT_READING}
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps({"agents": {"fovea-reviewer": agent}})
    return [*argv, prompt], env


def agy(prompt: str, model: str, locked: bool) -> tuple[list[str], dict[str, str]]:
    argv = ["agy", "-p", prompt, "--model", model, "--no-server"]
    if locked:
        deny = {"permissions": {"deny": ["write_file(*)", "command(*)"]}}
        argv += ["--mode", "plan", "--sandbox", "--settings", json.dumps(deny)]
        argv += ["--output-format", "json", "--json-schema", str(SCHEMA)]
    return argv, {}


RUNNERS = {"claude": claude, "codex": codex, "opencode": opencode, "agy": agy}
