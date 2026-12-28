"""The herdr header's view of the Triage List: its single most urgent alert, as two lines."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fovea.ui import hidden as ui_hidden
from fovea.ui.panel import key_of
from fovea.ui.triage import read_note
from fovea.ui.view import QUOTA_CAUSE, URGENT_CAUSES, Alert, Row, age, quoted_request, urgency_group


def _rank(alert: Alert) -> tuple[int, str]:
    return urgency_group([alert], False, "")[0], alert.since


def _candidates(rows: list[Row]) -> list[Row]:
    """Every row and helper holding an alert, in the list's own order."""
    flat = [r for row in rows for r in (row, *row.helpers) if r.alerts]
    return sorted(flat, key=lambda r: (r.stale, *min(map(_rank, r.alerts))))


def _request_first(alerts: tuple[Alert, ...]) -> Alert:
    return min(alerts, key=lambda a: (a.cause == QUOTA_CAUSE, a.cause not in URGENT_CAUSES, a.since))


def _entry(row: Row, now: str, names: Mapping[str, str], local_host: str) -> dict[str, Any]:
    alert = _request_first(row.alerts)
    name = names.get(key_of(row), "").strip() or row.name
    titled = " ".join(p for p in (row.ticket, name) if p)
    where = ""
    if row.stale:
        where = read_note(row, now)
    elif row.host != local_host:
        where = row.host
    return {
        "session_id": alert.session_id or row.session_id,
        "host": row.host,
        "project": row.project,
        "name": titled,
        # A summary restates the name in full words, so showing both repeats it.
        "headline": " ".join(p for p in (row.ticket, row.summary or name) if p),
        "cause": alert.cause.capitalize(),
        "request": quoted_request(alert),
        "waiting": age(alert.since, now),
        "where": where,
        "stale": row.stale,
    }


def model(
    rows: list[Row],
    now: str,
    *,
    names: Mapping[str, str] | None = None,
    local_host: str = "",
    hidden: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    found = _candidates(ui_hidden.visible_rows(rows, hidden or {}))
    return {"alert": _entry(found[0], now, names or {}, local_host) if found else None}
