"""OpenCode usage values from its database (internal layout) and server (experimental limits endpoint).

Only `session_v2` and `session_message` are read: other tables hold credentials."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from collections.abc import Collection, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex
from fovea.adapters.agent import opencode, values
from fovea.contracts import QuotaWindow, StatusInput

GO_PROVIDER = "opencode-go"
_MESSAGES = 200


def db_path(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    xdg = source.get("XDG_DATA_HOME", "").strip()
    return (Path(xdg) if xdg else Path.home() / ".local" / "share") / "opencode" / "opencode.db"


def _json(raw: Any) -> Mapping[str, Any]:
    try:
        return values.obj(json.loads(raw))
    except (TypeError, ValueError):
        return {}


Messages = list[tuple[str, Mapping[str, Any]]]


def _title(raw: Any) -> str:
    """OpenCode's placeholder title for an unnamed session is no name."""
    title = values.text(raw)
    return "" if title.startswith("New session - ") else title


def titles(native_ids: Collection[str], db: Path | None = None) -> dict[str, str]:
    """The titles of those sessions that have one; empty when unreadable."""
    marks = ",".join("?" * len(native_ids))
    try:
        conn = sqlite3.connect(f"{(db or db_path()).as_uri()}?mode=ro", uri=True, timeout=0.5)
        try:
            query = f"SELECT id, title FROM session_v2 WHERE id IN ({marks})"
            rows = conn.execute(query, tuple(native_ids)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return {str(native_id): title for native_id, raw in rows if (title := _title(raw))}


def _read(native_id: str, db: Path) -> tuple[Mapping[str, Any], float | None, str, Messages] | None:
    """(session model, cost, title, newest messages first); None when unreadable or unknown."""
    try:
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=0.5)
        try:
            row = conn.execute("SELECT model, cost, title FROM session_v2 WHERE id = ?", (native_id,)).fetchone()
            rows = conn.execute(
                "SELECT type, data FROM session_message WHERE session_id = ? AND type IN ('user', 'assistant') "
                "ORDER BY seq DESC LIMIT ?",
                (native_id, _MESSAGES),
            ).fetchall()
        finally:
            conn.close()
    except (sqlite3.Error, ValueError):
        return None
    if row is None:
        return None
    messages = [(str(kind), _json(data)) for kind, data in rows]
    return _json(row[0]) or _answering(messages), values.number(row[1]), _title(row[2]), messages


def _answering(messages: Messages) -> Mapping[str, Any]:
    """The model of the newest answer, for sessions whose row names none."""
    found = (values.obj(data.get("model")) for kind, data in messages if kind == "assistant")
    return next((model for model in found if model), {})


def _api(path: str, run: opencode.Runner) -> Any:
    try:
        res = run(["opencode", "api", "get", path], cwd=str(Path.home()), timeout=10)
        return values.obj(json.loads(res.stdout)).get("data") if res.returncode == 0 else None
    except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired):
        return None


def _model(models: Any, provider: Any, model_id: Any) -> Mapping[str, Any]:
    for model in models if isinstance(models, list) else []:
        if values.obj(model).get("providerID") == provider and model.get("id") == model_id:
            return values.obj(model)
    return {}


def _context(messages: list[tuple[str, Mapping[str, Any]]], models: Any) -> tuple[int | None, float | None]:
    for kind, data in messages:
        tokens = values.obj(data.get("tokens"))
        if kind != "assistant" or not tokens:
            continue
        cache = values.obj(tokens.get("cache"))
        parts = [values.integer(v) for v in (tokens.get("input"), cache.get("read"), cache.get("write"))]
        used = sum(p for p in parts if p is not None)
        answered = values.obj(data.get("model"))
        limit = values.obj(_model(models, answered.get("providerID"), answered.get("id")).get("limit"))
        window = values.integer(limit.get("context"))
        return used, used / window * 100 if window else None
    return None, None


def _millis(data: Mapping[str, Any], key: str) -> float | None:
    found = values.number(values.obj(data.get("time")).get(key))
    return None if found is None else found / 1000


def _times(messages: list[tuple[str, Mapping[str, Any]]]) -> tuple[float | None, float | None]:
    """(last output, seconds from the prompt to the end of the last finished turn)."""
    last: float | None = None
    ended: float | None = None
    for kind, data in messages:
        if kind == "assistant":
            done = _millis(data, "completed")
            last = last or done or _millis(data, "created")
            if ended is None and done is not None and data.get("finish") not in (None, "tool-calls"):
                ended = done
        elif ended is not None:
            started = _millis(data, "created")
            return last, None if started is None else ended - started
    return last, None


def _quota(window: Any) -> QuotaWindow | None:
    used = values.number(values.obj(window).get("percent"))
    if used is None:
        return None
    resets = values.number(window.get("resetsAt"))
    return QuotaWindow(used, None if resets is None else int(resets / 1000))


def status_input(native_id: str, run: opencode.Runner = ex.run, db: Path | None = None) -> StatusInput:
    status = StatusInput(tool=opencode.TOOL, native_id=native_id)
    found = _read(native_id, db or db_path())
    if found is None:
        return status
    chosen, cost, title, messages = found
    models = _api("/api/model", run)
    provider, model_id = chosen.get("providerID"), values.text(chosen.get("id"))
    variant = values.text(chosen.get("variant"))
    tokens, percent = _context(messages, models)
    last, turn = _times(messages)
    status = replace(
        status,
        session_name=title,
        model_id=model_id,
        model=values.text(_model(models, provider, chosen.get("id")).get("name")) or model_id,
        effort="" if variant == "default" else variant,
        context_tokens=tokens,
        context_percent=percent,
        # The Go plan records every session as free.
        cost_usd=None if provider == GO_PROVIDER and not cost else cost,
        last_output_at=last,
        turn_seconds=turn,
    )
    if provider != GO_PROVIDER:
        return status
    go = values.obj(values.obj(_api("/api/experimental/usage/limits", run)).get("go"))
    return replace(status, quota_5h=_quota(go.get("rolling")), quota_7d=_quota(go.get("weekly")))
