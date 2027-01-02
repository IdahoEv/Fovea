"""Claude Code: hook payloads, per-process session files, and the running check."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex
from fovea.adapters.agent import values
from fovea.contracts import AgentSessionFacts, QuotaWindow, StatusInput, StopResult

TOOL = "claude"
RUNNING = "running"
NOT_RUNNING = "not_running"
UNKNOWN = "unknown"
BACKGROUND_KINDS = ("bg", "background")
# `claude -p` runs through the SDK CLI entrypoint; interactive and `--bg` runs report `cli`.
HEADLESS_ENTRYPOINT = "sdk-cli"

Runner = Callable[..., ex.CommandResult]
Killer = Callable[[int, int], None]
Sleeper = Callable[[float], None]
Clock = Callable[[], float]
# `claude rm` usually takes effect within a poll; a process needs longer to exit after SIGTERM.
_RM_POLLS = 10
_RM_WAIT_SECONDS = 1.0
_SIGTERM_POLLS = 30
_STOP_INTERVAL_SECONDS = 0.1


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    custom = source.get("CLAUDE_CONFIG_DIR", "").strip()
    return Path(custom) if custom else Path.home() / ".claude"


def env_native_id(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return source.get("CLAUDE_CODE_SESSION_ID", "").strip()


def headless_run(env: Mapping[str, str] | None = None) -> bool:
    """Print mode (`claude -p`): the payload is identical to an interactive run, only this env differs."""
    source = os.environ if env is None else env
    return source.get("CLAUDE_CODE_ENTRYPOINT", "").strip() == HEADLESS_ENTRYPOINT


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


def session_files(files: Sequence[dict[str, Any]], native_id: str) -> list[dict[str, Any]]:
    """A crash leaves its process file behind, so dead ones count only when no live one exists."""
    mine = [d for d in files if d.get("sessionId") == native_id]
    return [d for d in mine if pid_alive(d["pid"])] or mine


def spare_native_ids(files: Sequence[dict[str, Any]]) -> set[str]:
    """Workers Claude warms ahead of time. They run the SessionStart hook before anyone uses them."""
    return {str(d["sessionId"]) for d in files if d.get("spare") is True and d.get("sessionId")}


def parked_sessions(files: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """A parked session's native ID -> the process file of the background job forked from it, which its
    terminal now shows."""
    live = [d for d in files if pid_alive(d["pid"])]
    jobs = {d["jobId"]: d for d in live if d.get("kind") in BACKGROUND_KINDS and isinstance(d.get("jobId"), str)}
    found: dict[str, dict[str, Any]] = {}
    for data in live:
        job = jobs.get(str(data.get("parkedJobId") or ""))
        if job and data.get("sessionId") and job.get("sessionId") not in (None, data["sessionId"]):
            found[str(data["sessionId"])] = job
    return found


def worktree_native_ids(in_worktree: Callable[[str], bool], env: Mapping[str, str] | None = None) -> list[str]:
    """Sessions of live Claude processes working in the worktree."""
    return [
        str(d["sessionId"])
        for d in process_files(env)
        if d.get("sessionId")
        and isinstance(d.get("cwd"), str)
        and in_worktree(d["cwd"])
        and pid_alive(d["pid"])
    ]


def process_for_session(native_id: str, env: Mapping[str, str] | None = None) -> tuple[int, str] | None:
    for data in session_files(process_files(env), native_id):
        return int(data["pid"]), str(data.get("procStart", ""))
    return None


def is_background(native_id: str, env: Mapping[str, str] | None = None) -> bool:
    return any(d.get("kind") in BACKGROUND_KINDS for d in session_files(process_files(env), native_id))


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_start(pid: int, run: Runner | None = None) -> str:
    runner = ex.run if run is None else run
    try:
        res = runner(["ps", "-o", "lstart=", "-p", str(pid)], env={**os.environ, "TZ": "UTC"}, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return " ".join(res.stdout.split()) if res.returncode == 0 else ""


def _same_start(recorded: str, actual: str) -> bool:
    return " ".join(recorded.split()) == " ".join(actual.split())


def background_session_ids(run: Runner | None = None) -> set[str] | None:
    runner = ex.run if run is None else run
    try:
        res = runner(["claude", "agents", "--json"], timeout=15)
    except (OSError, subprocess.TimeoutExpired):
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
    run: Runner | None = None,
    background: Callable[[Runner], set[str] | None] | None = None,
) -> str:
    """`running` when a live Claude process holds the session (PID + start time guard against PID reuse),
    `not_running` when no process does, `unknown` when the evidence conflicts or can't be read."""
    runner = ex.run if run is None else run
    live = process_for_session(native_id, env)
    if live is not None:
        live_pid, live_start = live
        if pid_alive(live_pid):
            actual = process_start(live_pid, runner)
            if not live_start or not actual or _same_start(live_start, actual):
                return RUNNING
    pid_unreadable = False
    if pid is not None and pid_alive(pid):
        actual = process_start(pid, runner)
        if process_started_at and actual and _same_start(process_started_at, actual):
            return RUNNING
        pid_unreadable = not actual
    bg = (background or background_session_ids)(runner)
    if bg is not None and native_id in bg:
        return RUNNING
    if pid_unreadable or (bg is None and live is None and pid is None):
        return UNKNOWN
    return NOT_RUNNING


def _job_id_for_session(native_id: str, env: Mapping[str, str] | None = None) -> str:
    for data in process_files(env):
        job_id = data.get("jobId")
        if data.get("sessionId") == native_id and isinstance(job_id, str):
            return job_id.strip()
    return ""


def _candidate_processes(
    native_id: str,
    pid: int | None,
    process_started_at: str,
    env: Mapping[str, str] | None,
) -> list[tuple[int, str]]:
    candidates: list[tuple[int, str]] = []
    live = process_for_session(native_id, env) if native_id else None
    if live is not None:
        live_pid, live_start = live
        if not live_start and pid == live_pid and process_started_at:
            live_start = process_started_at
        candidates.append((live_pid, live_start))
    if pid is not None and (live is None or pid != live[0]):
        candidates.append((pid, process_started_at))
    return candidates


def stop_session(
    native_id: str,
    *,
    pid: int | None = None,
    process_started_at: str = "",
    env: Mapping[str, str] | None = None,
    run: Runner | None = None,
    kill: Killer | None = None,
    sleep: Sleeper | None = None,
    clock: Clock | None = None,
) -> StopResult:
    runner = ex.run if run is None else run
    killer = os.kill if kill is None else kill
    sleeper = time.sleep if sleep is None else sleep
    now = time.monotonic if clock is None else clock

    rm_succeeded = False
    if native_id:
        target = _job_id_for_session(native_id, env) or native_id
        try:
            rm_res = runner(["claude", "rm", target], timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            rm_res = None
        if rm_res is not None and rm_res.returncode == 0:
            rm_succeeded = True
            deadline = now() + _RM_WAIT_SECONDS
            for attempt in range(_RM_POLLS + 1):
                if attempt:
                    sleeper(_STOP_INTERVAL_SECONDS)
                if running_state(
                    native_id, pid=pid, process_started_at=process_started_at, env=env, run=runner
                ) == NOT_RUNNING:
                    return StopResult(stopped=True, method="claude_rm")
                # Probes can each cost a command timeout, so the count alone can't bound the wait.
                if now() >= deadline:
                    break

    detail = "no_pid"
    blocker = ""
    live_candidate = False
    for cand_pid, expected_start in _candidate_processes(native_id, pid, process_started_at, env):
        if cand_pid <= 1 or cand_pid == os.getpid():
            detail = "unverified_pid"
            continue
        if not pid_alive(cand_pid):
            continue
        if not expected_start.strip():
            detail = "unverified_pid"
            live_candidate = True
            continue
        actual_start = process_start(cand_pid, runner)
        if not actual_start:
            detail = "unverified_pid"
            live_candidate = True
            continue
        if not _same_start(expected_start, actual_start):
            detail = "pid_reused"
            continue
        try:
            killer(cand_pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            blocker = blocker or "permission_denied"
            continue
        for attempt in range(_SIGTERM_POLLS + 1):
            if not pid_alive(cand_pid):
                break
            if attempt < _SIGTERM_POLLS:
                sleeper(_STOP_INTERVAL_SECONDS)
        if not pid_alive(cand_pid):
            check_pid = pid if pid is not None else cand_pid
            check_start = process_started_at if pid is not None else expected_start
            if running_state(
                native_id, pid=check_pid, process_started_at=check_start, env=env, run=runner
            ) == NOT_RUNNING:
                return StopResult(stopped=True, method="sigterm")
        blocker = blocker or "still_running"
    if rm_succeeded and not live_candidate and not blocker:
        # `claude rm` reported success and no live candidate process is left to account for.
        return StopResult(stopped=True, method="claude_rm")
    return StopResult(stopped=False, detail=blocker or detail)


Spawner = Callable[..., Any]
_SHUTDOWN_DELAY_SECONDS = "2"


def schedule_shutdown(
    native_id: str,
    *,
    env: Mapping[str, str] | None = None,
    spawn: Spawner | None = None,
    then: list[str] | None = None,
    cwd: str | Path | None = None,
) -> StopResult:
    """Remove the calling session with a detached `claude rm`, which runs once this process and the caller's
    turn have returned. The target is the recorded native id (resolved to its job id when one is on file), never
    the id requested at launch: a session claimed from a pre-warmed spare carries a different one. `then` is a
    command run after a successful removal (`claude rm` of a locked agent-view worktree removes the checkout
    but keeps its branch)."""
    if not native_id:
        return StopResult(stopped=False, detail="no_native_id")
    target = _job_id_for_session(native_id, env) or native_id
    launch = subprocess.Popen if spawn is None else spawn
    try:
        launch(
            [
                "sh", "-c",
                'sleep "$1"; claude rm "$2" >/dev/null 2>&1 || exit 1; shift 2; [ "$#" -eq 0 ] || "$@"',
                "sh", _SHUTDOWN_DELAY_SECONDS, target, *(then or []),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            cwd=cwd,
        )
    except OSError as exc:
        return StopResult(stopped=False, detail=f"spawn_failed: {exc}")
    return StopResult(stopped=True, method="claude_rm_scheduled")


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
        headless=headless_run(env),
    )


def _quota(value: Any) -> QuotaWindow | None:
    window = values.obj(value)
    used = values.number(window.get("used_percentage"))
    return None if used is None else QuotaWindow(used, values.integer(window.get("resets_at")))


def status_input(payload: Mapping[str, Any]) -> StatusInput:
    """Claude Code's statusline JSON."""
    workspace = values.obj(payload.get("workspace"))
    model = values.obj(payload.get("model"))
    context = values.obj(payload.get("context_window"))
    limits = values.obj(payload.get("rate_limits"))
    pr = values.obj(payload.get("pr"))
    cwd = str(workspace.get("current_dir") or payload.get("cwd") or "")
    return StatusInput(
        tool=TOOL,
        native_id=values.text(payload.get("session_id")),
        cwd=cwd,
        project=values.text(values.obj(workspace.get("repo")).get("name")),
        session_name=values.text(payload.get("session_name")),
        model_id=values.text(model.get("id")),
        model=values.text(model.get("display_name")),
        effort=values.text(values.obj(payload.get("effort")).get("level")),
        context_percent=values.number(context.get("used_percentage")),
        context_tokens=values.integer(context.get("total_input_tokens")),
        cost_usd=values.number(values.obj(payload.get("cost")).get("total_cost_usd")),
        quota_5h=_quota(limits.get("five_hour")),
        quota_7d=_quota(limits.get("seven_day")),
        pr_number=values.integer(pr.get("number")),
        pr_url=values.text(pr.get("url")),
        pr_review_state=values.text(pr.get("review_state")),
    )


def end_reason(raw: str) -> str:
    """Map Claude's SessionEnd `reason` to the record's `end_reason`."""
    if raw == "clear":
        return "clear"
    if raw in ("prompt_input_exit", "logout", "exit"):
        return "exit"
    return "unknown"


def resume_argv(native_id: str) -> tuple[str, ...]:
    return ("claude", "--resume", native_id)


def resume_command(native_id: str) -> str:
    return " ".join(resume_argv(native_id))
