"""Reads a session's linked workstream and renders its current name; empty when nothing is linked."""

from __future__ import annotations

from fovea.lifecycle.context import settings_for
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.ui.session_title import session_title


def current_title(session_id: str, cwd: str) -> str:
    try:
        session = query.read_session(session_id)
        ws_id = str((session or {}).get("workstream_id", ""))
        index = query.read_index(ws_id) if ws_id else None
        if index is None:
            return ""
        entry = query.load_workstream_entry(index)
        if entry.status != "ok" or not entry.record:
            return ""
        return session_title(session, entry.record, settings_for(cwd or ".", calling_tool="claude"))
    except (query.UnreadableRecord, RecordError, ValueError, OSError):
        return ""
