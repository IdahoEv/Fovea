"""Which Triage List rows a user hid on this machine, and when new activity brings one back."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from fovea.ui.view import Alert, Row


def row_key(row: Row) -> str:
    """Stable across lead changes and helper/standalone flips: a workstream or session keeps its key."""
    if row.kind == "host":
        return f"{row.host}:host:{row.host}"
    if row.kind == "workstream":
        return f"{row.host}:workstream:{row.workstream_id}"
    if row.kind == "worktree":
        return f"{row.host}:worktree:{row.path}"
    return f"{row.host}:session:{row.session_id}"


def owner_host(entry: Mapping[str, Any]) -> str:
    base = entry.get("baseline")
    return str(base.get("host", "")) if isinstance(base, Mapping) else ""


def _alert_fact(alert: Alert) -> list[str]:
    return [alert.wait_id, alert.cause, alert.request, alert.since]


def baseline(row: Row) -> dict[str, Any]:
    """What the row showed when it was hidden; any later change counts as new activity."""
    return {
        "host": row.host,
        "kind": row.kind,
        "name": row.name,
        "project": row.project,
        "revision": row.revision,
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
        "helpers": [
            [h.session_id, h.status, h.status_since, h.summary, h.pr, h.revision] for h in row.helpers
        ],
    }


def _same(stored: Mapping[str, Any], current: Mapping[str, Any], *, ignore: tuple[str, ...] = ()) -> bool:
    """Ignoring unverifiable `unknown`: a running probe that can't confirm is not new activity."""
    left = {k: v for k, v in stored.items() if k not in ignore}
    right = {k: v for k, v in current.items() if k not in ignore}
    if left.get("status") == "unknown" or right.get("status") == "unknown":
        left = {k: v for k, v in left.items() if k != "status"}
        right = {k: v for k, v in right.items() if k != "status"}
    return left == right


def _same_after_role_flip(row: Row, stored: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    if row.kind not in ("helper", "standalone") or stored.get("kind") not in ("helper", "standalone"):
        return False
    if stored.get("kind") == row.kind:
        return False
    return _same(stored, current, ignore=("kind", "revision"))


def is_hidden(row: Row, hidden: Mapping[str, Mapping[str, Any]]) -> bool:
    record = hidden.get(row_key(row))
    if not isinstance(record, Mapping):
        return False
    stored = record.get("baseline")
    if not isinstance(stored, Mapping):
        return False
    if row.stale:
        # Going stale is not activity; a fresh report returns the row only by changing its baseline.
        return True
    current = baseline(row)
    return _same(stored, current) or _same_after_role_flip(row, stored, current)


def visible_rows(rows: list[Row], hidden: Mapping[str, Mapping[str, Any]]) -> list[Row]:
    out: list[Row] = []
    for row in rows:
        if is_hidden(row, hidden):
            continue
        helpers = tuple(h for h in row.helpers if not is_hidden(h, hidden))
        out.append(replace(row, helpers=helpers) if helpers != row.helpers else row)
    return out
