"""Codex usage values from the thread's row in `state_*.sqlite` and the tail of its rollout file."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Collection, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from fovea.adapters.agent import codex, tail, values
from fovea.contracts import QuotaWindow, StatusInput

WINDOW_MINUTES = {"quota_5h": 300, "quota_7d": 10080}


def _thread(native_id: str, config: Path) -> tuple[str, str, str, str]:
    """(rollout path, model, effort, name); empty when unreadable."""
    db = codex.state_db(config)
    if db is None:
        return "", "", "", ""
    try:
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=0.5)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (native_id,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return "", "", "", ""
    found = dict(row) if row else {}
    rollout, model, effort = (str(found.get(key) or "") for key in ("rollout_path", "model", "reasoning_effort"))
    return rollout, model, effort, values.text(found.get("name"))


def thread_names(native_ids: Collection[str], config: Path | None = None) -> dict[str, str]:
    """The names of those threads that have one; empty when unreadable."""
    db = codex.state_db(config or codex.config_dir())
    if db is None:
        return {}
    marks = ",".join("?" * len(native_ids))
    try:
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=0.5)
        try:
            rows = conn.execute(f"SELECT id, name FROM threads WHERE id IN ({marks})", tuple(native_ids)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return {str(native_id): name for native_id, raw in rows if (name := values.text(raw))}


def _display_name(model_id: str, config: Path) -> str:
    try:
        cache = json.loads((config / "models_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return model_id
    models = values.obj(cache).get("models")
    for model in models if isinstance(models, list) else []:
        if values.obj(model).get("slug") == model_id:
            return values.text(model.get("display_name")) or model_id
    return model_id


def quota_window(window: Mapping[str, Any], now: float) -> QuotaWindow | None:
    used, resets = values.number(window.get("used_percent")), values.integer(window.get("resets_at"))
    # A window that has since reset no longer describes anything.
    if used is None or (resets is not None and resets < now):
        return None
    return QuotaWindow(used, resets)


def _quota(limits: Mapping[str, Any], minutes: int, now: float) -> QuotaWindow | None:
    for key in ("primary", "secondary"):
        window = values.obj(limits.get(key))
        if window.get("window_minutes") == minutes:
            return quota_window(window, now)
    return None


def _from_tokens(status: StatusInput, payload: Mapping[str, Any], now: float) -> StatusInput:
    info = values.obj(payload.get("info"))
    used = values.integer(values.obj(info.get("last_token_usage")).get("input_tokens"))
    window = values.integer(info.get("model_context_window"))
    limits = values.obj(payload.get("rate_limits"))
    quota = {name: _quota(limits, minutes, now) for name, minutes in WINDOW_MINUTES.items()}
    percent = used / window * 100 if used is not None and window else None
    return replace(
        status, context_tokens=used, context_percent=percent,
        quota_5h=quota["quota_5h"], quota_7d=quota["quota_7d"],
    )


def status_input(native_id: str, config: Path | None = None, *, now: float | None = None) -> StatusInput:
    """Codex reports no cost."""
    config = config or codex.config_dir()
    rollout, model, effort, name = _thread(native_id, config)
    status = StatusInput(
        tool=codex.TOOL, native_id=native_id, session_name=name, model_id=model, effort=effort
    )
    seen_tokens = seen_turn = seen_context = False
    for entry in tail.newest_first(rollout):
        payload = values.obj(entry.get("payload"))
        kind = payload.get("type")
        if kind == "token_count" and not seen_tokens and payload.get("info"):
            seen_tokens = True
            status = _from_tokens(status, payload, time.time() if now is None else now)
            status = replace(status, last_output_at=tail.epoch(entry.get("timestamp")))
        elif kind == "task_complete" and not seen_turn:
            seen_turn = True
            millis = values.number(payload.get("duration_ms"))
            status = replace(status, turn_seconds=None if millis is None else millis / 1000)
        elif entry.get("type") == "turn_context" and not seen_context:
            seen_context = True
            status = replace(
                status,
                model_id=values.text(payload.get("model")) or status.model_id,
                effort=values.text(payload.get("effort")) or status.effort,
            )
        if seen_tokens and seen_turn and seen_context:
            break
    return replace(status, model=_display_name(status.model_id, config) if status.model_id else "")
