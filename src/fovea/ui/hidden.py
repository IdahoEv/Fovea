"""Which Triage List rows a user hid on this machine, and when new activity brings one back."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from fovea.ui.view import Alert, Row


def row_key(row: Row) -> str:
    """Stable across lead changes: a workstream keeps its key when its lead session changes."""
    if row.kind == "host":
        return f"{row.host}:host:{row.host}"
    if row.kind == "workstream":
        return f"{row.host}:workstream:{row.workstream_id}"
    if row.kind == "worktree":
        return f"{row.host}:worktree:{row.path}"
    return f"{row.host}:{row.kind}:{row.session_id}"


def _alert_fact(alert: Alert) -> list[str]:
    return [alert.wait_id, alert.cause, alert.request, alert.since]


def baseline(row: Row) -> dict[str, Any]:
    """What the row showed when it was hidden; any later change counts as new activity."""
    return {
        "kind": row.kind,
        "alerts": [_alert_fact(a) for a in row.alerts],
        "status": row.status,
        "status_since": row.status_since,
        "summary": row.summary,
        "tags": [t for t in row.tags if t != "!"],
        "pr": row.pr,
        "done": row.done,
        "ready_to_merge": row.ready_to_merge,
        "remaining": list(row.remaining),
        "waiting_on_teammate": row.waiting_on_teammate,
        "note": row.note,
        "helpers": [[h.session_id, h.status, h.status_since, h.summary, h.pr] for h in row.helpers],
    }


def is_hidden(row: Row, hidden: Mapping[str, Mapping[str, Any]]) -> bool:
    record = hidden.get(row_key(row))
    if not isinstance(record, Mapping):
        return False
    stored = record.get("baseline")
    if not isinstance(stored, Mapping):
        return False
    if row.stale:
        # Going stale is not activity; only the host's own fresh report can bring a row back.
        return True
    return baseline(row) == stored


def visible_rows(rows: list[Row], hidden: Mapping[str, Mapping[str, Any]]) -> list[Row]:
    out: list[Row] = []
    for row in rows:
        if is_hidden(row, hidden):
            continue
        helpers = tuple(h for h in row.helpers if not is_hidden(h, hidden))
        out.append(replace(row, helpers=helpers) if helpers != row.helpers else row)
    return out
