"""What a row is called: the most specific name a session or workstream has recorded."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fovea.contracts import NamingContext, TicketFact
from fovea.settings.layers import SettingsContext
from fovea.ui.names import derive_key

_NAME_TAGS = re.compile(r"^(\[[^\]]*\]\s*)+")
# The slug given to a ticket whose title yields no words; it says less than the title does.
_PLACEHOLDER_SLUG = re.compile(r"ticket [\w-]*\d[\w-]*")


def untagged(name: str) -> str:
    """An agent's session name without the tags Fovea's launch label put in front of it."""
    return _NAME_TAGS.sub("", name).strip()


def session_name(session: Mapping[str, Any], reading: Mapping[str, Any] | None = None) -> str:
    if session.get("goal"):
        return str(session["goal"])
    named = untagged(str((reading or {}).get("session_name") or ""))
    if named:
        return named
    named_from = str(session.get("finished_cwd") or session.get("cwd", ""))
    purpose = str(session.get("purpose", ""))
    where = Path(named_from).name if named_from else ""
    return " ".join(p for p in (purpose, where) if p) or str(session.get("id", ""))


def workstream_key(record: Mapping[str, Any], settings_ctx: SettingsContext | None) -> str:
    tickets = tuple(
        TicketFact(provider=str(t.get("provider", "")), id=str(t.get("id", "")))
        for t in record.get("tickets", [])
        if isinstance(t, dict)
    )
    if not tickets or settings_ctx is None:
        return ""
    return derive_key(NamingContext(tickets=tickets, slug=str(record.get("slug", ""))), settings_ctx)


def workstream_label(record: Mapping[str, Any]) -> str:
    slug, title = str(record.get("slug") or ""), str(record.get("title") or "")
    if title and _PLACEHOLDER_SLUG.fullmatch(slug):
        return title
    return slug or title or str(record.get("id", ""))


def workstream_name(record: Mapping[str, Any], settings_ctx: SettingsContext | None) -> str:
    return f"{workstream_key(record, settings_ctx)} {workstream_label(record)}".strip()
