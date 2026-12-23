"""The session reading: how a `StatusInput` is stored, and reading it from agents that don't push one."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from fovea.adapters.agent import codex, codex_usage, opencode, opencode_usage
from fovea.contracts import QuotaWindow, StatusInput

Reading = dict[str, Any]


def session_id(status: StatusInput) -> str:
    return f"{status.tool}-{status.native_id}" if status.native_id else ""


def to_reading(status: StatusInput) -> Reading:
    model = {k: v for k, v in (("id", status.model_id), ("name", status.model)) if v}
    context = {
        k: v
        for k, v in (("used_percentage", status.context_percent), ("input_tokens", status.context_tokens))
        if v is not None
    }
    quota = {
        name: {k: v for k, v in (("used_percentage", w.used_percent), ("resets_at", w.resets_at)) if v is not None}
        for name, w in (("5h", status.quota_5h), ("7d", status.quota_7d))
        if w is not None
    }
    fields: Reading = {
        "tool": status.tool,
        "session_id": session_id(status),
        "model": model,
        "effort": status.effort,
        "context": context,
        "cost_usd": status.cost_usd,
        "quota": quota,
        "last_output_at": status.last_output_at,
        "turn_seconds": status.turn_seconds,
    }
    return {k: v for k, v in fields.items() if v not in (None, "", {})}


def _window(value: Any) -> QuotaWindow | None:
    used = value.get("used_percentage") if isinstance(value, dict) else None
    return QuotaWindow(float(used), value.get("resets_at")) if isinstance(used, (int, float)) else None


def from_reading(session: Mapping[str, Any], reading: Mapping[str, Any], project: str) -> StatusInput:
    model = reading.get("model") or {}
    context = reading.get("context") or {}
    quota = reading.get("quota") or {}
    return StatusInput(
        tool=str(session.get("tool", "")),
        native_id=str(session.get("native_id", "")),
        cwd=str(session.get("cwd", "")),
        project=project,
        model_id=str(model.get("id", "")),
        model=str(model.get("name", "")),
        effort=str(reading.get("effort", "")),
        context_percent=context.get("used_percentage"),
        context_tokens=context.get("input_tokens"),
        cost_usd=reading.get("cost_usd"),
        quota_5h=_window(quota.get("5h")),
        quota_7d=_window(quota.get("7d")),
        last_output_at=reading.get("last_output_at"),
        turn_seconds=reading.get("turn_seconds"),
    )


def pulled(session: Mapping[str, Any]) -> Reading | None:
    """A fresh reading for Codex and OpenCode, which have no statusline hook to push one."""
    readers: dict[str, Callable[[str], StatusInput]] = {codex.TOOL: codex_usage.status_input, opencode.TOOL: opencode_usage.status_input}
    reader = readers.get(str(session.get("tool", "")))
    native_id = str(session.get("native_id", ""))
    if reader is None or not native_id:
        return None
    try:
        return to_reading(reader(native_id))
    except Exception:  # an agent's internal layout can change under us; the footer must still draw
        return None


def pulled_for(sessions: Iterable[Mapping[str, Any]], ids: Collection[str]) -> dict[str, Reading]:
    found = {str(s.get("id")): pulled(s) for s in sessions if s.get("id") in ids}
    return {sid: reading for sid, reading in found.items() if reading is not None}
