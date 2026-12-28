"""`fovea statusline`: render Claude Code's or agy's statusline and keep the session's latest reading,
or serve Codex's over MCP.

Runs every few seconds, so it keeps its imports small and writes nothing but the reading."""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from fovea.adapters.agent import agy, agy_usage, claude, claude_usage, codex
from fovea.adapters.worktree import git
from fovea.commands import placement, readings
from fovea.contracts import StatusInput
from fovea.lifecycle.context import settings_for
from fovea.record import paths, query, store
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve_all
from fovea.ui import statusline as ui

Record = dict[str, Any]


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("statusline", help="Render an agent's statusline from the JSON on stdin")
    parser.add_argument("--tool", choices=(claude.TOOL, agy.TOOL, codex.TOOL), default=claude.TOOL)


def _save_reading(status: StatusInput) -> None:
    if not status.native_id:
        return
    try:
        store.write_reading(readings.session_id(status), readings.to_reading(status))
    except (OSError, ValueError):
        pass  # a reading is disposable; the statusline still has to render


def _session(status: StatusInput) -> Record | None:
    if not status.native_id:
        return None
    try:
        return query.read_session(readings.session_id(status))
    except (query.UnreadableRecord, ValueError):
        return None


def _workstream(session: Record | None, status: StatusInput) -> tuple[Record | None, bool]:
    """(record, unreadable). A recorded session shows only the workstream it is linked to."""
    try:
        if session is not None:
            ws_id = str(session.get("workstream_id", ""))
            index = query.read_index(ws_id) if ws_id else None
            if index is None:
                return None, False
            entry = query.load_workstream_entry(index)
            return entry.record, entry.status == "unreadable"
        worktree = paths.find_worktree_root(status.cwd) if status.cwd else None
        read = query.read_workstream(worktree) if worktree is not None else None
        return (read.record if read else None), False
    except (query.UnreadableRecord, RecordError, ValueError):
        return None, True


def _directory_project(cwd: str, worktree: Path | None) -> str:
    """Name the repository rather than the subdirectory or linked worktree the agent is in."""
    gitdir = paths.git_dir(worktree) if worktree is not None else None
    return paths.repo_slug(gitdir).rpartition("/")[2] if gitdir is not None else Path(cwd).name


def render(status: StatusInput) -> str:
    worktree = paths.find_worktree_root(status.cwd) if status.cwd else None
    if not status.project:
        status = replace(status, project=_directory_project(status.cwd, worktree))
    session = _session(status)
    workstream, unreadable = _workstream(session, status)
    settings = settings_for(status.cwd or ".", calling_tool=status.tool, worktree=worktree)
    values = resolve_all(settings)
    if not placement.agent_draws(status.tool, values, os.environ):
        return ""
    facts = ui.StatusFacts(
        status=status,
        session=session,
        workstream=workstream,
        workstream_unreadable=unreadable,
        sync=git.tree_sync(worktree) if worktree is not None else None,
    )
    width = values.get(f"ui.width.{ui.SCREEN}")
    return ui.render_statusline(
        ui.status_values(facts, settings, project_color=str(values.get("project.color", ""))),
        values.get(f"ui.templates.{ui.SCREEN}"),
        width=width if isinstance(width, int) else None,
    )


def _read_input(tool: str) -> StatusInput:
    payload = claude.parse_hook_payload(sys.stdin.read())
    if tool == agy.TOOL:
        return agy_usage.status_input(payload)
    last, turn = claude_usage.turn_times(str(payload.get("transcript_path") or ""))
    return replace(claude.status_input(payload), last_output_at=last, turn_seconds=turn)


def run(tool: str = claude.TOOL) -> int:
    if tool == codex.TOOL:
        from fovea.commands import codex_statusline

        codex_statusline.serve(render, sys.stdin, sys.stdout)
        return 0
    status = _read_input(tool)
    _save_reading(status)
    try:
        line = render(status)
        if line:
            print(line)
    except Exception as exc:  # the agent shows only stdout; a traceback would leave the line blank
        print(f"fovea statusline: {exc}")
    return 0


def handle(args: argparse.Namespace) -> int:
    return run(args.tool)
