"""agy's statusline JSON, plus turn timing from the transcript it names."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from fovea.adapters.agent import agy, tail, values
from fovea.contracts import QuotaWindow, StatusInput

_EFFORT_SUFFIX = re.compile(r"\s*\((none|minimal|low|medium|high|xhigh|max)\)$", re.I)


def _quota(buckets: Mapping[str, Any], name: str) -> QuotaWindow | None:
    bucket = values.obj(buckets.get(name))
    left = values.number(bucket.get("remaining_fraction"))
    if left is None or bucket.get("disabled"):
        return None
    resets = tail.epoch(bucket.get("reset_time"))
    return QuotaWindow((1 - left) * 100, None if resets is None else int(resets))


def turn_times(transcript_path: str, *, idle: bool) -> tuple[float | None, float | None]:
    """(last model step, seconds of the last finished turn)."""
    last: float | None = None
    ended: float | None = None
    running = not idle
    for entry in tail.newest_first(transcript_path):
        stamp = tail.epoch(entry.get("created_at"))
        if entry.get("source") == "MODEL":
            last = last or stamp
            ended = ended or stamp
        elif entry.get("type") == "USER_INPUT":
            if running:
                running, ended = False, None
            elif ended is not None and stamp is not None:
                return last, ended - stamp
    return last, None


def status_input(payload: Mapping[str, Any]) -> StatusInput:
    workspace = values.obj(payload.get("workspace"))
    model = values.obj(payload.get("model"))
    context = values.obj(payload.get("context_window"))
    buckets = values.obj(payload.get("quota"))
    name = values.text(model.get("display_name"))
    family = "gemini" if "gemini" in f"{model.get('id')} {name}".lower() else "3p"
    suffix = _EFFORT_SUFFIX.search(name)
    effort = values.text(model.get("effort")) or (suffix.group(1).lower() if suffix else "")
    last, turn = turn_times(
        values.text(payload.get("transcript_path")), idle=payload.get("agent_state") == "idle"
    )
    return StatusInput(
        tool=agy.TOOL,
        native_id=values.text(payload.get("conversation_id") or payload.get("session_id")),
        cwd=str(workspace.get("current_dir") or payload.get("cwd") or ""),
        model_id=values.text(model.get("id")),
        model=_EFFORT_SUFFIX.sub("", name),
        effort=effort,
        context_percent=values.number(context.get("used_percentage")),
        context_tokens=values.integer(context.get("total_input_tokens")),
        cost_usd=values.number(values.obj(payload.get("cost")).get("total_usd")),
        quota_5h=_quota(buckets, f"{family}-5h"),
        quota_7d=_quota(buckets, f"{family}-weekly"),
        last_output_at=last,
        turn_seconds=turn,
    )
