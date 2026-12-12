"""`fovea statusline`: render Claude Code's statusline and keep the session's latest reading.

Runs every few seconds, so it keeps its imports small and writes nothing but the reading."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from fovea.adapters.agent import claude
from fovea.adapters.worktree import git
from fovea.contracts import StatusInput
from fovea.lifecycle.context import settings_for
from fovea.record import paths, query, store
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve_all
from fovea.ui import statusline as ui

Record = dict[str, Any]


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    subparsers.add_parser("statusline", help="Render Claude Code's statusline from the JSON on stdin")


def _session_id(status: StatusInput) -> str:
    return f"{status.tool}-{status.native_id}" if status.native_id else ""


def _reading(status: StatusInput) -> Record:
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
    fields: Record = {
        "tool": status.tool,
        "session_id": _session_id(status),
        "model": model,
        "effort": status.effort,
        "context": context,
        "cost_usd": status.cost_usd,
        "quota": quota,
    }
    return {k: v for k, v in fields.items() if v not in (None, "", {})}


def _save_reading(status: StatusInput) -> None:
    if not status.native_id:
        return
    try:
        store.write_reading(_session_id(status), _reading(status))
    except (OSError, ValueError):
        pass  # a reading is disposable; the statusline still has to render


def _session(status: StatusInput) -> Record | None:
    if not status.native_id:
        return None
    try:
        return query.read_session(_session_id(status))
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
    if gitdir is None:
        return Path(cwd).name
    common = paths.common_dir(gitdir)
    return common.parent.name if common.name.startswith(".") else common.name.removesuffix(".git")


def render(status: StatusInput) -> str:
    worktree = paths.find_worktree_root(status.cwd) if status.cwd else None
    if not status.project:
        status = replace(status, project=_directory_project(status.cwd, worktree))
    session = _session(status)
    workstream, unreadable = _workstream(session, status)
    settings = settings_for(status.cwd or ".", calling_tool=status.tool, worktree=worktree)
    values = resolve_all(settings)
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


def run() -> int:
    status = claude.status_input(claude.parse_hook_payload(sys.stdin.read()))
    _save_reading(status)
    try:
        print(render(status))
    except Exception as exc:  # Claude shows only stdout; a traceback would leave the line blank
        print(f"fovea statusline: {exc}")
    return 0


def handle(args: argparse.Namespace) -> int:
    del args
    return run()
