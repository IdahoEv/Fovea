"""The workstream's current session name: the launch label's template re-rendered with today's tags."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fovea.contracts import NamingContext, TicketFact
from fovea.settings.layers import SettingsContext
from fovea.ui import tags as tag_rules
from fovea.ui.names import surface_name


def session_title(
    session: Mapping[str, Any] | None,
    workstream: Mapping[str, Any] | None,
    settings: SettingsContext,
) -> str:
    if not workstream or not workstream.get("tickets"):
        return ""
    ws = dict(workstream)
    flagged = bool(tag_rules.open_attention(ws) or tag_rules.open_attention(dict(session or {})))
    tickets = tuple(
        TicketFact(provider=str(t.get("provider", "")), id=str(t.get("id", "")))
        for t in ws["tickets"]
        if isinstance(t, dict)
    )
    naming = NamingContext(
        tickets=tickets,
        slug=str(ws.get("slug", "")),
        provider=tickets[0].provider if tickets else "",
        tags=tag_rules.format_tags(tag_rules.workstream_tags(ws, attention=flagged)),
    )
    return surface_name("session", naming, settings)
