"""The session reading: how a `StatusInput` is stored, and reading it from agents that don't push one."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Collection, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from fovea.adapters import exec as ex
from fovea.adapters.agent import codex, codex_usage, opencode, opencode_usage
from fovea.contracts import QuotaWindow, StatusInput
from fovea.record.schema import utc_now

Reading = dict[str, Any]
_EXTRAS = ("session_name", "pr_number", "pr_url", "pr_review_state")
# Well inside the timeout a remote collector puts on the whole snapshot.
_BUDGET_SECONDS = 4.0
_CALL_SECONDS = 3.0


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
        **{name: getattr(status, name) for name in _EXTRAS},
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
        session_name=str(reading.get("session_name", "")),
        pr_number=reading.get("pr_number"),
        pr_url=str(reading.get("pr_url", "")),
        pr_review_state=str(reading.get("pr_review_state", "")),
    )


def _budgeted() -> opencode.Runner:
    """Asks each question once, and stops asking when the shared time budget is spent."""
    deadline = time.monotonic() + _BUDGET_SECONDS
    answers: dict[tuple[str, ...], ex.CommandResult] = {}

    def run(argv: list[str], *, cwd: str | None = None, timeout: float = _CALL_SECONDS) -> ex.CommandResult:
        key = tuple(argv)
        if key not in answers:
            answers[key] = ex.CommandResult(1, "", "no answer")
            left = min(timeout, _CALL_SECONDS, deadline - time.monotonic())
            if left > 0:
                try:
                    answers[key] = ex.run(argv, cwd=cwd, timeout=left)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
        return answers[key]

    return run


def _source_time(at: float | None) -> str:
    """When the source said it, so an old quota reads as stale."""
    if at is None:
        return utc_now()
    try:
        return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return utc_now()


def pulled(session: Mapping[str, Any], run: opencode.Runner | None = None) -> Reading | None:
    """A fresh reading for Codex and OpenCode, which have no statusline hook to push one."""
    tool, native_id = str(session.get("tool", "")), str(session.get("native_id", ""))
    if tool not in (codex.TOOL, opencode.TOOL) or not native_id:
        return None
    try:
        if tool == codex.TOOL:
            status = codex_usage.status_input(native_id)
            read_at = _source_time(status.last_output_at)
        else:
            status = opencode_usage.status_input(native_id, run or _budgeted())
            read_at = utc_now()  # the server is asked for current limits
        return {**to_reading(status), "read_at": read_at}
    except Exception:  # an agent's internal layout can change under us; the footer must still draw
        return None


def pulled_for(sessions: Iterable[Mapping[str, Any]], ids: Collection[str]) -> dict[str, Reading]:
    run = _budgeted()
    found = {str(s.get("id")): pulled(s, run) for s in sessions if s.get("id") in ids}
    return {sid: reading for sid, reading in found.items() if reading is not None}


def with_names(sessions: Iterable[Mapping[str, Any]], found: Mapping[str, Reading]) -> dict[str, Reading]:
    """`found` plus the session names of Codex and OpenCode sessions that have no goal to be called by."""
    named = dict(found)
    unnamed = [s for s in sessions if not s.get("goal") and s.get("native_id")]
    for tool, read in ((codex.TOOL, codex_usage.thread_names), (opencode.TOOL, opencode_usage.titles)):
        ids = {str(s.get("native_id")): str(s.get("id")) for s in unnamed if s.get("tool") == tool}
        if not ids:
            continue
        for native_id, name in read(ids).items():
            sid = ids[native_id]
            named[sid] = {**named.get(sid, {}), "session_name": name}
    return named
