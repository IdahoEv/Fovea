"""The herdr panel's view of the Triage List: the same rows, sectioned, with text ready to draw."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from fovea.ui import hidden as ui_hidden
from fovea.ui import tags as tag_rules
from fovea.ui.triage import GROUP_KEYS, group_title, outcome_text, status_text
from fovea.ui.view import Row, age, remove_id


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


def named_row(row: Row) -> Row:
    """A governor has no goal of its own, so it is named for its project."""
    if row.role != "governor":
        return row
    project = row.project.rpartition("/")[2]
    return replace(row, goal=f"{project} Governor".strip())


def _tags(row: Row) -> list[str]:
    tags = [t for t in row.tags if t != "!"]
    return [*tags, "GOV"] if row.role == "governor" else tags


def _last_seen(row: Row, now: str) -> str:
    if row.status_since:
        return age(row.status_since, now)
    if row.stale and row.read_at:
        return age(row.read_at, now)
    return ""


def _entry(
    row: Row, now: str, names: Mapping[str, str], details: Mapping[str, str], local_host: str,
    hidden: Mapping[str, Mapping[str, Any]], show_hidden: bool,
) -> dict[str, Any]:
    key = key_of(row)
    name = names.get(key, "").strip()
    helpers = [
        {**_entry(h, now, names, details, local_host, hidden, show_hidden), "always_shown": bool(h.alerts)}
        for h in row.helpers
        if show_hidden or not ui_hidden.is_hidden(h, hidden)
    ]
    return {
        "key": key,
        "detail_id": _detail_id(row, local_host),
        "remove_id": remove_id(row),
        "session_id": row.session_id,
        "host": row.host,
        "host_name": row.host_display,
        "project": row.project,
        "kind": row.kind,
        "glyph": row.glyph,
        "agent": row.agent,
        "tool": row.tool,
        "role": row.role,
        "ticket": row.ticket,
        "attention": tag_rules.format_tags([t for t in row.tags if t == "!"]),
        "tags": tag_rules.format_tags(_tags(row)),
        "name": " ".join(p for p in (row.ticket, name or row.name) if p),
        "detail": details.get(key, "").strip(),
        "state": row.status,
        "status": status_text(row, now),
        "last_seen": _last_seen(row, now),
        "summary": row.summary,
        "outcome": outcome_text(row, now),
        "needs_you": bool(row.alerts) or row.ready_to_merge,
        "done": row.done,
        "stale": row.stale,
        "hidden": ui_hidden.is_hidden(row, hidden),
        "terminal": row.terminal,
        "parked": row.parked,
        "park_id": row.workstream_id if row.kind == "workstream" and not row.stale else "",
        "helpers": helpers,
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
    hidden: Mapping[str, Mapping[str, Any]] | None = None,
    show_hidden: bool = False,
) -> dict[str, Any]:
    """Filter choices come from every row, so a filter can always be changed back."""
    hidden_map = hidden or {}
    shown = [
        r for r in rows
        if (not project or r.project == project) and (not host or r.is_on(host))
        and (show_hidden or not ui_hidden.is_hidden(r, hidden_map))
    ]
    groups: dict[str, list[Row]] = {}
    for row in (r for r in shown if not r.stale and not r.parked):
        name = group_title(row, group_by) if group_by in GROUP_KEYS else ""
        groups.setdefault(name, []).append(row)
    stale = [r for r in shown if r.stale]
    parked = [r for r in shown if r.parked and not r.stale]
    sections = [(name, False, members) for name, members in groups.items()]
    if stale:
        sections.append(("Stale", True, stale))
    if parked:
        sections.append(("Parked", False, parked))
    return {
        "read_at": now,
        "projects": sorted({r.project for r in rows if r.project}),
        "hosts": [
            {"id": host_id, "name": label}
            for label, host_id in sorted({(r.host_display, r.host) for r in rows if r.host})
        ],
        "sections": [
            {
                "title": title, "stale": old,
                **({"parked": True} if members is parked else {}),
                "entries": [
                    _entry(r, now, names or {}, details or {}, local_host, hidden_map, show_hidden)
                    for r in members
                ],
            }
            for title, old, members in sections
        ],
    }
