"""The herdr panel's view of the Triage List: the same rows, sectioned, with text ready to draw."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fovea.ui import tags as tag_rules
from fovea.ui.triage import GROUP_KEYS, outcome_text, status_text
from fovea.ui.view import Row, age


def key_of(row: Row) -> str:
    # Two hosts can hold a worktree at the same path.
    return f"{row.host}:{row.session_id or row.workstream_id or row.path}"


def _detail_id(row: Row, local_host: str) -> str:
    """What `fovea show` can resolve; another host's report names no worktree without a record."""
    if row.kind == "worktree":
        # Two repos can hold worktrees on one branch name.
        return row.path if row.host == local_host else ""
    if row.kind == "helper":
        return row.session_id
    return row.workstream_id or row.session_id


def _label(row: Row) -> str:
    if row.ticket:
        return row.ticket
    if not row.role or row.role == "implement":
        return ""
    return row.role.capitalize()


def _last_seen(row: Row, now: str) -> str:
    if row.status_since:
        return age(row.status_since, now)
    if row.stale and row.read_at:
        return age(row.read_at, now)
    return ""


def _entry(
    row: Row, now: str, names: Mapping[str, str], details: Mapping[str, str], local_host: str
) -> dict[str, Any]:
    key = key_of(row)
    name = names.get(key, "").strip()
    return {
        "key": key_of(row),
        "detail_id": _detail_id(row, local_host),
        "session_id": row.session_id,
        "host": row.host,
        "project": row.project,
        "kind": row.kind,
        "glyph": row.glyph,
        "agent": row.agent,
        "tool": row.tool,
        "role": row.role,
        "ticket": row.ticket,
        "label": _label(row),
        "attention": tag_rules.format_tags([t for t in row.tags if t == "!"]),
        "tags": tag_rules.format_tags([t for t in row.tags if t != "!"]),
        "name": name or row.name,
        "detail": details.get(key, "").strip(),
        "state": row.status,
        "status": status_text(row, now),
        "last_seen": _last_seen(row, now),
        "summary": row.summary,
        "outcome": outcome_text(row, now),
        "needs_you": bool(row.alerts) or row.ready_to_merge,
        "done": row.done,
        "stale": row.stale,
        "terminal": row.terminal,
        "helpers": [
            {**_entry(h, now, names, details, local_host), "always_shown": bool(h.alerts)} for h in row.helpers
        ],
    }


def model(
    rows: list[Row],
    now: str,
    *,
    group_by: str = "",
    project: str = "",
    host: str = "",
    names: Mapping[str, str] | None = None,
    details: Mapping[str, str] | None = None,
    local_host: str = "",
) -> dict[str, Any]:
    """Filter choices come from every row, so a filter can always be changed back."""
    shown = [r for r in rows if (not project or r.project == project) and (not host or r.host == host)]
    groups: dict[str, list[Row]] = {}
    for row in (r for r in shown if not r.stale):
        name = getattr(row, group_by) or f"(no {group_by})" if group_by in GROUP_KEYS else ""
        groups.setdefault(name, []).append(row)
    stale = [r for r in shown if r.stale]
    sections = [(name, False, members) for name, members in groups.items()]
    if stale:
        sections.append(("Stale", True, stale))
    return {
        "read_at": now,
        "projects": sorted({r.project for r in rows if r.project}),
        "hosts": sorted({r.host for r in rows if r.host}),
        "sections": [
            {
                "title": title, "stale": old,
                "entries": [_entry(r, now, names or {}, details or {}, local_host) for r in members],
            }
            for title, old, members in sections
        ],
    }
