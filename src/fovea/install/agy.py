"""agy delivery: config location, skill pointer wrapper text and the lifecycle hooks file."""

from __future__ import annotations

import json
from pathlib import Path

from fovea.install import assets, pointers

BACKEND = "agy"

# Routine fovea subcommands auto-allowed in agy; `merge` is intentionally excluded so it still prompts.
ROUTINE_FOVEA_COMMANDS: tuple[str, ...] = (
    "config",
    "phase",
    "next",
    "session",
    "dismiss",
    "takeover",
    "handoff",
    "rename",
    "summary",
    "template",
    "clear-alert",
    "clear-stale",
    "list",
    "show",
    "snapshot",
    "refresh",
    "project-config",
    "prompt",
    "start",
    "discuss",
    "iterate",
    "state-dir",
    "open-pr",
    "request-review",
    "review-unattended",
    "review-bots",
    "run-reviewer",
    "worktree",
    "statusline",
    "sync",
    "tracker",
    "repo-facts",
    "pending-actions",
    "project-review-config",
    "project-review-apply",
    "project-review-record",
    "project-review-report",
    "panel",
    "jump",
    "footer",
    "header",
)


def command_grants() -> list[str]:
    return [f"command(fovea {name})" for name in ROUTINE_FOVEA_COMMANDS]


def config_dir(override: str | None = None) -> Path:
    explicit = (override or "").strip()
    return Path(explicit).expanduser().resolve() if explicit else (Path.home() / ".gemini" / "config").resolve()


def cli_dir(override: str | None = None) -> Path:
    explicit = (override or "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    return (Path.home() / ".gemini" / "antigravity-cli").resolve()


def skills_dir(directory: Path) -> Path:
    return directory / "skills"


def wrapper_text(name: str, clone: Path, description: str) -> str:
    return pointers.wrapper_text(name, clone, description, BACKEND)


def hooks_path(directory: Path) -> Path:
    return directory / "hooks.json"


def settings_path(directory: Path) -> Path:
    return directory / "settings.json"


def config_path(directory: Path) -> Path:
    return directory / "config.json"


def hooks_text() -> str:
    """agy's `hooks.json`: one named hook (`fovea`) whose handlers come from `assets/data/hooks.yaml`."""
    events = assets.load_yaml("assets", "data", "hooks.yaml")["agy"]
    handlers = {event: [{"type": "command", "command": command}] for event, command in events.items()}
    return json.dumps({"fovea": handlers}, indent=2) + "\n"
