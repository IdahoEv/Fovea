"""Agent hook entry point (`fovea-hook <event>`): Claude Code lifecycle hooks into session records."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from fovea.adapters.agent import agy, claude, codex, detect
from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import attention, park, projects, review_runners, subagent
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv, build_env
from fovea.lifecycle.session_title import current_title

EVENTS = {
    "sessionstart": "session-start",
    "sessionend": "session-end",
    "permissionrequest": "permission-request",
    "notification": "notification",
    "userpromptsubmit": "user-prompt-submit",
    "posttooluse": "post-tool-use",
    "stop": "stop",
}
# The hook layer may not import git code, so these run as CLI commands.
WORKTREE_EVENTS = {"worktreecreate": "create", "worktreeremove": "remove"}


def normalize_event(name: str) -> str:
    return EVENTS.get(name.replace("-", "").replace("_", "").lower(), "")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fovea-hook", description="Fovea agent hook dispatcher")
    parser.add_argument(
        "event",
        nargs="?",
        default="",
        help="SessionStart, SessionEnd, PermissionRequest, Notification, UserPromptSubmit, PostToolUse, Stop, or Worktree*",
    )
    parser.add_argument("--tool", default=claude.TOOL, help="Agent tool name (claude, codex or agy have hooks)")
    return parser


def _context_output(event_name: str, record: dict[str, Any], messages: Sequence[str]) -> str:
    lines = [f"session_id: {record['id']}", session_lc.role_line(record), *messages]
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": "\n".join(lines)}}
    )


def _ensure(facts: AgentSessionFacts, env: LifecycleEnv) -> dict[str, Any]:
    return session_lc.start_from_pending(facts, env=env).record


def _capture(facts: AgentSessionFacts, env: LifecycleEnv, os_env: Mapping[str, str]) -> None:
    identity = detect.own_terminal(facts.tool, facts.native_id, facts.pid is not None, os_env)
    if identity:
        sid = session_lc.session_id_of(facts.tool, facts.native_id)
        session_lc.capture_terminal(sid, *identity, env=env)


class _Spawned:
    def __init__(self, native_id: str, parent: str) -> None:
        self.native_id, self.parent = native_id, parent

    def parent_native_id(self, native_id: str) -> str:
        return self.parent if native_id == self.native_id else ""


def _declare_subagent(facts: AgentSessionFacts, parent: str, env: LifecycleEnv) -> None:
    """Recorded with its parent before anything else, so it takes no pending launch."""
    probe = _Spawned(facts.native_id, parent)
    found = subagent.declaration_for(probe, facts.tool, facts.native_id, env.state_root)
    session_lc.start(facts, env=env, declaration=found.declaration, link_reason="subagent", apply_existing=True)


def _adopt_parked(facts: AgentSessionFacts, env: LifecycleEnv, os_env: Mapping[str, str]) -> None:
    for parent, job in claude.parked_sessions(claude.process_files(os_env)).items():
        if job.get("sessionId") != facts.native_id:
            continue
        parked_id = session_lc.session_id_of(facts.tool, parent)
        session_lc.adopt_parked(session_lc.session_id_of(facts.tool, facts.native_id), parked_id, env=env)
        # The job carries the conversation on, so a prompt there answers what the parked session asked.
        attention.clear_session(
            parked_id, cleared_by="reply", resolution="answered", env=env, keep=attention.DERIVED_CAUSES
        )


def _dialog_answered(sid: str, env: LifecycleEnv) -> None:
    attention.clear_session(sid, cleared_by="reply", resolution="answered", env=env, keep=attention.DERIVED_CAUSES)
    session_lc.set_activity(sid, "working", env=env)


def on_session_start(facts: AgentSessionFacts, env: LifecycleEnv) -> str:
    entry = facts.entry
    messages: list[str] = []
    if entry == "clear":
        result = session_lc.start_after_clear(facts, env=env)
    elif entry == "fork":
        result = session_lc.start_fork(facts, env=env)
    elif entry == "resume":
        result = session_lc.start(facts, env=env)
        if session_lc.is_unrecorded(result.record):
            return _context_output("SessionStart", result.record, [])
        rec = session_lc.reconcile(result.record["id"], env=env, clear_attention=False, activity="idle")
        return _context_output("SessionStart", rec.record, rec.messages[1:])
    elif entry == "compact":
        result = session_lc.start(facts, env=env)
    else:
        result = session_lc.start_from_pending(facts, env=env)
    messages.extend(result.messages)
    return _context_output("SessionStart", result.record, messages)


def _has_open(record: dict[str, Any], cause: str) -> bool:
    return any(e.get("cause") == cause for e in attention.open_entries(record))


def _permission(record: dict[str, Any], payload: Mapping[str, Any], env: LifecycleEnv) -> None:
    if _has_open(record, "permission"):
        session_lc.set_activity(record["id"], "waiting", env=env)
        return
    tool_name = str(payload.get("tool_name") or "a tool")
    attention.raise_session(record["id"], cause="permission", request=f"Allow {tool_name}?", env=env)


_TITLE_EVENTS = {"user-prompt-submit": "UserPromptSubmit", "stop": "Stop"}


def _title_output(event: str, sid: str, tool: str, cwd: str) -> str:
    """Claude applies a hook's `sessionTitle`; nothing else pushes phase changes into its session name."""
    name = _TITLE_EVENTS.get(event)
    if tool != claude.TOOL or not name:
        return ""
    title = current_title(sid, cwd)
    if not title:
        return ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": name, "sessionTitle": title}})


def dispatch(
    event: str, payload: Mapping[str, Any], env: LifecycleEnv, os_env: Mapping[str, str], tool: str = claude.TOOL
) -> str:
    if tool == codex.TOOL:
        # Finding the lock holder costs a process scan; only the first event records a PID.
        facts = codex.facts_from_payload(payload, os_env, with_process=event == "session-start")
    else:
        facts = claude.facts_from_payload(payload, os_env)
    if not facts.native_id:
        raise ValueError("hook payload has no session_id")
    sid = session_lc.session_id_of(facts.tool, facts.native_id)
    parent = codex.rollout_parent(facts.transcript_path) if tool == codex.TOOL else ""
    if parent:
        _declare_subagent(facts, parent, env)
    if event == "session-start":
        output = on_session_start(facts, env)
        if not parent:
            _capture(facts, env, os_env)
        return output
    if event == "session-end":
        session_lc.start(facts, env=env)
        session_lc.end(sid, reason=claude.end_reason(facts.end_reason), env=env)
        return ""
    record = _ensure(facts, env)
    if session_lc.is_unrecorded(record):
        return _title_output(event, sid, tool, facts.cwd)
    if event == "permission-request":
        _permission(record, payload, env)
    elif event == "notification":
        kind = str(payload.get("notification_type") or "")
        message = str(payload.get("message") or "")
        if kind == "permission_prompt" or (not kind and "permission" in message.lower()):
            _permission(record, payload, env)
        elif kind == "elicitation_dialog" and not _has_open(record, "question"):
            attention.raise_session(sid, cause="question", request=message[:200], env=env)
        else:
            session_lc.set_activity(sid, "waiting", env=env)
    elif event == "user-prompt-submit":
        if tool == claude.TOOL:
            _adopt_parked(facts, env, os_env)
        result = session_lc.reconcile(sid, env=env, clear_attention=True, activity="working")
        if not parent:
            park.user_prompted(result.record, str(payload.get("prompt") or ""), env=env)
            _capture(facts, env, os_env)
    elif event == "post-tool-use":
        if payload.get("tool_name") in ("AskUserQuestion", "ExitPlanMode"):
            _dialog_answered(sid, env)
    elif event == "stop":
        session_lc.set_activity(sid, "idle", env=env)
    return _title_output(event, sid, tool, facts.cwd)


def dispatch_agy(event_name: str, payload: Mapping[str, Any], env: LifecycleEnv, os_env: Mapping[str, str]) -> str:
    facts = agy.facts_from_payload(payload, os_env)
    if not facts.native_id:
        raise ValueError("hook payload has no conversationId")
    sid = session_lc.session_id_of(facts.tool, facts.native_id)
    event = agy.event_for(event_name, payload)
    parent = agy.parent_native_id(facts.native_id) if event else ""
    if parent:
        _declare_subagent(facts, parent, env)
    if event:
        # Only the start may found a record: agy's print-mode signal lives in the SessionStart
        # payload alone, so a later event cannot tell a denied print run from an interactive one.
        result = session_lc.start_from_pending(facts, env=env, create=event == "session-start")
        if event != "session-start" and session_lc.is_unrecorded(result.record):
            return "{}"
    if event == "user-prompt-submit":
        prompted = session_lc.reconcile(sid, env=env, clear_attention=True, activity="working")
        if not parent:
            park.user_prompted(prompted.record, "", env=env)
            _capture(facts, env, os_env)
    elif event == "stop":
        session_lc.set_activity(sid, "idle", env=env)
    # agy parses hook stdout as strict protojson, so the reply is always an empty object.
    return "{}"


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    os_env: Mapping[str, str] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.event:
        parser.print_help()
        return 0
    verb = WORKTREE_EVENTS.get(args.event.replace("-", "").replace("_", "").lower())
    if verb and args.tool == claude.TOOL:
        # Unlike other events, a failure here must fail: Claude takes stdout as the worktree's path.
        os.execvp("fovea", ["fovea", "worktree", "hook", verb])
        return 1
    if args.tool not in (claude.TOOL, codex.TOOL, agy.TOOL):
        print(f"fovea-hook: unknown tool {args.tool!r}", file=sys.stderr)
        return 0
    event = args.event if args.tool == agy.TOOL else normalize_event(args.event)
    if not event:
        print(f"fovea-hook: unknown event {args.event!r}", file=sys.stderr)
        return 0
    environ = os.environ if os_env is None else os_env
    if environ.get(review_runners.RUNNER_ENV_MARKER):
        if args.tool == agy.TOOL:
            print("{}")
        return 0
    payload = claude.parse_hook_payload((stdin or sys.stdin).read())
    try:
        cwd = agy.payload_cwd(payload) if args.tool == agy.TOOL else str(payload.get("cwd") or os.getcwd())
        env = build_env(cwd, sink_factory=lambda tdir, log_dir: JsonlSink(Path(tdir), log_dir))
        projects.register_quietly(cwd, env)
        output = (
            dispatch_agy(event, payload, env, environ)
            if args.tool == agy.TOOL
            else dispatch(event, payload, env, environ, args.tool)
        )
    except Exception as exc:  # a hook must never break the agent session
        print(f"fovea-hook {event}: {exc}", file=sys.stderr)
        return 0
    if output:
        print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
