"""Composition shared by commands: lifecycle env, per-agent probes, and calling-session resolution."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from fovea.adapters.agent import claude, detect, opencode
from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv, build_env
from fovea.record import paths, query

Record = dict[str, Any]
KNOWN_TOOLS = ("claude", "opencode")


def lifecycle_env(cwd: str | Path) -> LifecycleEnv:
    return build_env(cwd, sink_factory=lambda tdir, log_dir: JsonlSink(Path(tdir), log_dir))


class ClaudeProbe:
    tool = "claude"

    def __init__(self) -> None:
        self._background: set[str] | None = None
        self._fetched = False

    def _background_ids(self, run: Any) -> set[str] | None:
        # One `claude agents --json` per command, however many sessions are checked.
        if not self._fetched:
            self._background = claude.background_session_ids(run)
            self._fetched = True
        return self._background

    def env_native_id(self) -> str:
        return claude.env_native_id()

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return None

    def running_state(self, record: Record, caller_native_id: str = "") -> str:
        if caller_native_id and record.get("native_id") == caller_native_id:
            return session_lc.RUNNING
        proc = record.get("process") if isinstance(record.get("process"), dict) else {}
        assert isinstance(proc, dict)
        return claude.running_state(
            str(record.get("native_id", "")),
            pid=proc.get("pid"),
            process_started_at=str(proc.get("started_at", "")),
            background=self._background_ids,
        )


class OpenCodeProbe:
    tool = "opencode"

    def __init__(self) -> None:
        self._lists: dict[str, list[str] | None] = {}

    def _listed(self, cwd: str) -> list[str] | None:
        if cwd not in self._lists:
            self._lists[cwd] = opencode.listed_native_ids(cwd)
        return self._lists[cwd]

    def env_native_id(self) -> str:
        return opencode.env_native_id()

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return opencode.listed_native_ids(cwd)

    def running_state(self, record: Record, caller_native_id: str = "") -> str:
        native = str(record.get("native_id", ""))
        cwd = str(record.get("cwd", ""))
        if not cwd:
            return session_lc.UNKNOWN
        ids = self._listed(cwd)
        if ids is None:
            return session_lc.UNKNOWN
        if native not in ids:
            return session_lc.REMOVED
        return session_lc.RUNNING if caller_native_id and native == caller_native_id else session_lc.UNKNOWN


PROBES: dict[str, type[ClaudeProbe] | type[OpenCodeProbe]] = {"claude": ClaudeProbe, "opencode": OpenCodeProbe}


def probe_for(tool: str) -> ClaudeProbe | OpenCodeProbe | None:
    cls = PROBES.get(tool)
    return cls() if cls is not None else None


def running_check(caller_session_id: str = "") -> session_lc.RunningCheck:
    caller_native = caller_session_id.partition("-")[2]
    probes: dict[str, ClaudeProbe | OpenCodeProbe | None] = {}

    def check(record: Record) -> str:
        tool = str(record.get("tool", ""))
        if tool not in probes:
            probes[tool] = probe_for(tool)
        probe = probes[tool]
        if probe is None:
            return session_lc.UNKNOWN
        is_caller = caller_session_id and record.get("id") == caller_session_id
        return probe.running_state(record, caller_native if is_caller else "")

    return check


def add_session_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--session", default="", help="Calling session ID (<tool>-<native_id>)")
    parser.add_argument("--tool", default="", choices=["", *KNOWN_TOOLS], help="Calling agent tool")
    parser.add_argument("--dir", default=".", help="Working directory (default: current)")


def calling_tool(args: argparse.Namespace) -> str:
    if args.session:
        return str(args.session).partition("-")[0]
    return str(args.tool or detect.calling_tool(os.environ))


def resolve_session(args: argparse.Namespace, env: LifecycleEnv) -> session_lc.Resolution:
    tool = calling_tool(args)
    probe = probe_for(tool)
    if probe is None:
        raise session_lc.CallingSessionError(
            "cannot tell which agent is calling; pass --session <tool>-<native_id> or --tool claude|opencode"
        )
    cwd = str(Path(args.dir).resolve())
    process: tuple[int, str] | None = None
    if tool == "claude":
        native = str(args.session).partition("-")[2] if args.session else claude.env_native_id()
        process = claude.process_for_session(native) if native else None
    return session_lc.resolve_calling(
        cwd=cwd, probe=probe, env=env, explicit_id=str(args.session or ""), process=process
    )


def worktree_of(directory: str | Path) -> Path | None:
    return paths.find_worktree_root(directory)


def worktree_for_workstream(workstream_id: str) -> Path | None:
    entry = query.read_index(workstream_id)
    return Path(entry["path"]) if entry and isinstance(entry.get("path"), str) else None


def fail(message: str, code: int = 1) -> int:
    print(f"error: {message}", file=sys.stderr)
    return code
