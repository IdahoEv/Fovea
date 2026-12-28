"""Where a statusline shows in herdr: the agent's own line, the footer under its pane, or both."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# Only these agents can draw their own. Codex can't tell it is in herdr, so it has no `herdr-footer`.
KEYS = {
    "claude": "ui.herdr.claude-statusline",
    "agy": "ui.herdr.agy-statusline",
    "codex": "ui.herdr.codex-statusline",
}
NATIVE = "native"
FOOTER = "herdr-footer"
BOTH = "both"


def footer_shows(tool: str, values: Mapping[str, Any]) -> bool:
    if values.get("ui.herdr.footer") is not True:
        return False
    key = KEYS.get(tool)
    return key is None or values.get(key) in (FOOTER, BOTH)


def footer_blank(tool: str, values: Mapping[str, Any]) -> bool:
    """The agent's own line is the only one wanted, so the strip under it shows nothing, not the pane title."""
    key = KEYS.get(tool)
    return key is not None and values.get("ui.herdr.footer") is True and values.get(key) not in (FOOTER, BOTH)


def agent_draws(tool: str, values: Mapping[str, Any], env: Mapping[str, str]) -> bool:
    """With the footer off, `herdr-footer` would leave no statusline at all, so the agent keeps drawing."""
    if not env.get("HC_TERMINAL_ID", "").strip() or values.get("ui.herdr.footer") is not True:
        return True
    key = KEYS.get(tool)
    return key is None or values.get(key) != FOOTER
