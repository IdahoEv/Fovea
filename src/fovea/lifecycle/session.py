"""Session record use cases."""

from __future__ import annotations

from typing import Any

from fovea.lifecycle.context import LifecycleEnv
from fovea.record import write as record_write
from fovea.record.write import Record


def session_context(record: Record) -> dict[str, Any]:
    ctx: dict[str, Any] = {"tool": record.get("tool", ""), "session_id": record.get("id", "")}
    if record.get("workstream_id"):
        ctx["workstream_id"] = record["workstream_id"]
    if record.get("repo"):
        ctx["repo"] = record["repo"]
    return ctx


def destroy(session_id: str, *, env: LifecycleEnv, tickets: list[dict[str, str]] | None = None) -> Record | None:
    """Delete a session record after `session.destroyed` is logged (kept on disk if logging fails)."""

    def log_destroyed(record: Record) -> object:
        fields: dict[str, Any] = {"tool": record.get("tool", ""), "native_id": record.get("native_id", "")}
        if record.get("transcript_path"):
            fields["transcript_path"] = record["transcript_path"]
        else:
            fields["transcript_gap"] = "unsupported"
        context = session_context(record)
        if tickets and record.get("workstream_id"):
            context["tickets"] = tickets
        return env.emitter.emit("session.destroyed", fields, context=context)

    gate = log_destroyed if env.emitter.enabled else None
    return record_write.destroy_session(session_id, before_delete=gate, root=env.state_root)
