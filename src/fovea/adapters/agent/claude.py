"""Claude Code: hook payloads, per-process session files, and the running check."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex
from fovea.contracts import AgentSessionFacts, QuotaWindow, StatusInput

TOOL = "claude"
RUNNING = "running"
NOT_RUNNING = "not_running"
UNKNOWN = "unknown"

Runner = Callable[..., ex.CommandResult]


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    custom = source.get("CLAUDE_CONFIG_DIR", "").strip()
    return Path(custom) if custom else Path.home() / ".claude"


def env_native_id(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return source.get("CLAUDE_CODE_SESSION_ID", "").strip()


def process_files(env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Claude's live per-process files (`<config>/sessions/<pid>.json`)."""
    out: list[dict[str, Any]] = []
    directory = config_dir(env) / "sessions"
    if not directory.is_dir():
        return out
    for file in directory.glob("*.json"):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("pid"), int):
            out.append(data)
    return out


def process_for_session(native_id: str, env: Mapping[str, str] | None = None) -> tuple[int, str] | None:
    for data in process_files(env):
        if data.get("sessionId") == native_id:
            return int(data["pid"]), str(data.get("procStart", ""))
    return None


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_start(pid: int, run: Runner = ex.run) -> str:
    res = run(["ps", "-o", "lstart=", "-p", str(pid)], env={**os.environ, "TZ": "UTC"})
    return " ".join(res.stdout.split()) if res.returncode == 0 else ""


def _same_start(recorded: str, actual: str) -> bool:
    return " ".join(recorded.split()) == " ".join(actual.split())


def background_session_ids(run: Runner = ex.run) -> set[str] | None:
    try:
        res = run(["claude", "agents", "--json"], timeout=15)
    except (OSError, TimeoutError):
        return None
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    return {str(item.get("sessionId")) for item in data if isinstance(item, dict) and item.get("sessionId")}


def running_state(
    native_id: str,
    *,
    pid: int | None = None,
    process_started_at: str = "",
    env: Mapping[str, str] | None = None,
    run: Runner = ex.run,
    background: Callable[[Runner], set[str] | None] | None = None,
) -> str:
    """`running` when a live Claude process holds the session (PID + start time guard against PID reuse),
    `not_running` when no process does, `unknown` when the evidence conflicts or can't be read."""
    live = process_for_session(native_id, env)
    if live is not None:
        live_pid, live_start = live
        if pid_alive(live_pid):
            actual = process_start(live_pid, run)
            if not live_start or not actual or _same_start(live_start, actual):
                return RUNNING
    pid_unreadable = False
    if pid is not None and pid_alive(pid):
        actual = process_start(pid, run)
        if process_started_at and actual and _same_start(process_started_at, actual):
            return RUNNING
        pid_unreadable = not actual
    bg = (background or background_session_ids)(run)
    if bg is not None and native_id in bg:
        return RUNNING
    if pid_unreadable or (bg is None and live is None and pid is None):
        return UNKNOWN
    return NOT_RUNNING


def parse_hook_payload(text: str) -> dict[str, Any]:
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def facts_from_payload(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> AgentSessionFacts:
    native_id = str(payload.get("session_id") or env_native_id(env))
    process = process_for_session(native_id, env) if native_id else None
    previous = str(payload.get("previous_session_id") or payload.get("parent_session_id") or "")
    return AgentSessionFacts(
        tool=TOOL,
        native_id=native_id,
        cwd=str(payload.get("cwd") or os.getcwd()),
        transcript_path=str(payload.get("transcript_path") or ""),
        pid=process[0] if process else None,
        process_started_at=process[1] if process else "",
        entry=str(payload.get("source") or "startup"),
        end_reason=str(payload.get("reason") or ""),
        previous_native_id=previous,
    )


def _object(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _number(value: Any) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _integer(value: Any) -> int | None:
    number = _number(value)
    return None if number is None else int(number)


def _quota(value: Any) -> QuotaWindow | None:
    window = _object(value)
    used = _number(window.get("used_percentage"))
    return None if used is None else QuotaWindow(used, _integer(window.get("resets_at")))


def status_input(payload: Mapping[str, Any]) -> StatusInput:
    """Claude Code's statusline JSON."""
    workspace = _object(payload.get("workspace"))
    model = _object(payload.get("model"))
    context = _object(payload.get("context_window"))
    limits = _object(payload.get("rate_limits"))
    pr = _object(payload.get("pr"))
    cwd = str(workspace.get("current_dir") or payload.get("cwd") or "")
    return StatusInput(
        tool=TOOL,
        native_id=_text(payload.get("session_id")),
        cwd=cwd,
        project=_text(_object(workspace.get("repo")).get("name")) or Path(cwd).name,
        session_name=_text(payload.get("session_name")),
        model_id=_text(model.get("id")),
        model=_text(model.get("display_name")),
        effort=_text(_object(payload.get("effort")).get("level")),
        context_percent=_number(context.get("used_percentage")),
        context_tokens=_integer(context.get("total_input_tokens")),
        cost_usd=_number(_object(payload.get("cost")).get("total_cost_usd")),
        quota_5h=_quota(limits.get("five_hour")),
        quota_7d=_quota(limits.get("seven_day")),
        pr_number=_integer(pr.get("number")),
        pr_url=_text(pr.get("url")),
        pr_review_state=_text(pr.get("review_state")),
    )


def end_reason(raw: str) -> str:
    """Map Claude's SessionEnd `reason` to the record's `end_reason`."""
    if raw == "clear":
        return "clear"
    if raw in ("prompt_input_exit", "logout", "exit"):
        return "exit"
    return "unknown"


def resume_command(native_id: str) -> str:
    return f"claude --resume {native_id}"
