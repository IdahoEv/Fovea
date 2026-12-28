"""The thread snapshot Codex hands a statusline provider."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from fovea.adapters.agent import codex, values
from fovea.contracts import QuotaWindow, StatusInput

_MAIN_LIMIT = "codex"


def _quota(limits: Any, minutes: int, now: float) -> QuotaWindow | None:
    snapshots = [values.obj(item) for item in limits] if isinstance(limits, list) else []
    # Per-model limits can share a window length; the account's own limit comes first.
    for snapshot in sorted(snapshots, key=lambda item: item.get("limit_id") != _MAIN_LIMIT):
        for key in ("primary_limit", "secondary_limit"):
            window = values.obj(snapshot.get(key))
            if window.get("window_minutes") != minutes:
                continue
            used, resets = values.number(window.get("used_percent")), values.integer(window.get("resets_at"))
            if used is None or (resets is not None and resets < now):
                return None
            return QuotaWindow(used, resets)
    return None


def status_input(snapshot: Mapping[str, Any], *, now: float | None = None) -> StatusInput:
    thread = values.obj(snapshot.get("thread"))
    model = values.obj(thread.get("model"))
    usage = values.obj(thread.get("usage"))
    context = values.obj(usage.get("context"))
    limits = values.obj(snapshot.get("account")).get("rate_limits")
    at = time.time() if now is None else now
    return StatusInput(
        tool=codex.TOOL,
        native_id=values.text(thread.get("id")),
        cwd=values.text(values.obj(thread.get("workspace")).get("cwd")),
        session_name=values.text(thread.get("name")),
        model_id=values.text(model.get("id")),
        model=values.text(model.get("display_name")),
        effort=values.text(model.get("reasoning_level")),
        context_percent=values.number(context.get("used_percentage")),
        context_tokens=values.integer(context.get("used_tokens")),
        cost_usd=values.number(values.obj(usage.get("cost")).get("total_cost_usd")),
        quota_5h=_quota(limits, 300, at),
        quota_7d=_quota(limits, 10080, at),
    )
