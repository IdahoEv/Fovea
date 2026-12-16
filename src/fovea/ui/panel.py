"""The herdr panel's view of the Triage List: the same rows, sectioned, with text ready to draw."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fovea.ui import tags as tag_rules
from fovea.ui.triage import GROUP_KEYS, outcome_text, status_note, status_text
from fovea.ui.view import Row


def key_of(row: Row) -> str:
    return row.session_id or row.workstream_id or row.path or row.host


def _entry(row: Row, now: str, titles: Mapping[str, str]) -> dict[str, Any]:
    default = f"{row.name} {tag_rules.format_tags(list(row.tags))}".strip()
    title = titles.get(key_of(row), "").strip()
    return {
        "key": key_of(row),
        "detail_id": row.workstream_id or row.session_id or (row.name if row.kind == "worktree" else ""),
        "session_id": row.session_id,
        "host": row.host,
        "glyph": row.glyph,
        "agent": row.agent,
        "title": title or default,
        # A `list_row` template shows the status itself, so only what it leaves out follows it.
        "status": status_note(row, now) if title else status_text(row, now),
        "summary": row.summary,
        "outcome": outcome_text(row, now),
        "needs_you": bool(row.alerts) or row.ready_to_merge,
        "done": row.done,
        "stale": row.stale,
        "terminal": row.terminal,
        "helpers": [
            {**_entry(h, now, titles), "always_shown": bool(h.alerts)} for h in row.helpers
        ],
    }


def model(
    rows: list[Row],
    now: str,
    *,
    group_by: str = "",
    project: str = "",
    host: str = "",
    titles: Mapping[str, str] | None = None,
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
            {"title": title, "stale": old, "entries": [_entry(r, now, titles or {}) for r in members]}
            for title, old, members in sections
        ],
    }
