"""agy (Antigravity CLI): hook payloads, presence locks and the conversation summaries DB.

A live conversation holds an `flock` on `presence/<id>.lock`; finished ones leave the file behind.
The summaries DB names each conversation's workspace, parent and last run status. Neither exists
before the first prompt, so a session with no evidence is `unknown`, never `not_running`.
"""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from fovea.contracts import AgentSessionFacts, StopResult

TOOL = "agy"
RUNNING = "running"
NOT_RUNNING = "not_running"
UNKNOWN = "unknown"

HELD = "held"
FREE = "free"
ABSENT = "absent"

_RUN_STATUS_RUNNING = "CASCADE_RUN_STATUS_RUNNING"
_DB_TIMEOUT_SECONDS = 1.0


def data_dir(root: Path | None = None) -> Path:
    return root if root is not None else Path.home() / ".gemini" / "antigravity-cli"


def env_native_id(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return source.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()


def _first_workspace(payload: Mapping[str, Any]) -> str:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        return cwd
    spaces = payload.get("workspacePaths")
    if isinstance(spaces, list) and spaces and isinstance(spaces[0], str):
        return spaces[0]
    return ""


def payload_cwd(payload: Mapping[str, Any]) -> str:
    return _first_workspace(payload) or os.getcwd()


def facts_from_payload(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> AgentSessionFacts:
    """Facts from a hook payload (camelCase protojson on stdin); the environment fills a missing ID.

    Print mode is identified by the payload carrying the initial prompt: `--print` sessions start
    with one, a fresh interactive conversation does not. Fovea's own `--prompt-interactive`
    launches stay recorded through their pending launch declaration.
    """
    native_id = str(payload.get("conversationId") or env_native_id(env))
    transcript = payload.get("transcriptPath")
    return AgentSessionFacts(
        tool=TOOL,
        native_id=native_id,
        cwd=payload_cwd(payload),
        transcript_path=transcript if isinstance(transcript, str) else "",
        headless=bool(str(payload.get("lastUserInput") or "").strip()),
    )


def event_for(name: str, payload: Mapping[str, Any]) -> str:
    """The Fovea event for an agy hook event; `PreInvocation` fires before every model call, so only
    the first of a turn is a user prompt. Protojson omits a zero, so a missing number is the first."""
    if name == "SessionStart":
        return "session-start"
    if name == "Stop":
        return "stop"
    if name == "PreInvocation" and payload.get("invocationNum", 0) == 0:
        return "user-prompt-submit"
    return ""


def presence_lock(native_id: str, root: Path | None) -> Path | None:
    if not native_id or "/" in native_id or native_id.startswith("."):
        return None
    return data_dir(root) / "presence" / f"{native_id}.lock"


def lock_state(native_id: str, root: Path | None = None) -> str:
    """`held` while a live agy process owns the conversation, `free` for a stale lock file, `absent`
    when there is none. Taking the lock to test it is released at once."""
    path = presence_lock(native_id, root)
    if path is None:
        return ABSENT
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return ABSENT
    except OSError:
        return UNKNOWN
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return HELD
        except OSError:
            return UNKNOWN
        fcntl.flock(fd, fcntl.LOCK_UN)
        return FREE
    finally:
        os.close(fd)


def held_lock(native_id: str, root: Path | None = None) -> Path | None:
    """The conversation's lock file while a live process owns it."""
    return presence_lock(native_id, root) if lock_state(native_id, root) == HELD else None


@dataclass(frozen=True)
class Summary:
    id: str
    title: str
    workspaces: tuple[str, ...]
    status: str
    parent_id: str
    not_fully_idle: bool
    killed: bool
    last_modified: str

    @property
    def running(self) -> bool:
        return self.status == _RUN_STATUS_RUNNING

    @property
    def is_subagent(self) -> bool:
        return bool(self.parent_id)


def _workspaces(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, str) or not raw.strip():
        return ()
    try:
        uris = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(uris, list):
        return ()
    found: list[str] = []
    for uri in uris:
        parsed = urlparse(uri) if isinstance(uri, str) else None
        if parsed is not None and parsed.scheme == "file" and parsed.path:
            found.append(unquote(parsed.path))
    return tuple(found)


def read_summaries(root: Path | None = None) -> dict[str, Summary] | None:
    """Every conversation row by ID; None when the DB is missing or can't be read."""
    db_path = data_dir(root) / "conversation_summaries.db"
    if not db_path.is_file():
        return None
    try:
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=_DB_TIMEOUT_SECONDS)
    except sqlite3.Error:
        return None
    try:
        rows = db.execute(
            "SELECT conversation_id, title, workspace_uris, status, parent_conversation_id, "
            "not_fully_idle, killed, CAST(last_modified_time AS TEXT) FROM conversation_summaries"
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return {
        str(r[0]): Summary(
            id=str(r[0]),
            title=str(r[1] or ""),
            workspaces=_workspaces(r[2]),
            status=str(r[3] or ""),
            parent_id=str(r[4] or ""),
            not_fully_idle=bool(r[5]),
            killed=bool(r[6]),
            last_modified=str(r[7] or ""),
        )
        for r in rows
    }


def parent_native_id(native_id: str, root: Path | None = None) -> str:
    """The conversation that spawned this one; "" when it has none or the DB doesn't know it yet."""
    row = (read_summaries(root) or {}).get(native_id)
    return row.parent_id if row is not None else ""


def running_state(
    native_id: str, root: Path | None = None, summaries: Mapping[str, Summary] | None = None
) -> str:
    """The lock decides. Where the DB claims a run the lock does not back, or there is no evidence at
    all, the answer is `unknown`."""
    lock = lock_state(native_id, root)
    if lock == HELD:
        return RUNNING
    if lock == UNKNOWN:
        return UNKNOWN
    rows = summaries if summaries is not None else read_summaries(root)
    row = rows.get(native_id) if rows is not None else None
    if row is not None and row.killed:
        return NOT_RUNNING
    if row is not None and (row.running or row.not_fully_idle):
        return UNKNOWN
    if row is not None or lock == FREE:
        return NOT_RUNNING
    return UNKNOWN


def discover(root: Path | None = None) -> list[AgentSessionFacts]:
    """Top-level conversations that are live or claimed live, found without herdr; stale lock files and
    finished conversations are not sessions. Subagent conversations belong to their parent."""
    rows = read_summaries(root)
    presence = data_dir(root) / "presence"
    candidates: dict[str, Summary | None] = {}
    if presence.is_dir():
        for lock in sorted(presence.glob("*.lock")):
            native_id = lock.stem
            if lock_state(native_id, root) == HELD:
                candidates[native_id] = rows.get(native_id) if rows is not None else None
    for native_id, summary in (rows or {}).items():
        if (summary.running or summary.not_fully_idle) and not summary.killed:
            candidates.setdefault(native_id, summary)
    found: list[AgentSessionFacts] = []
    for native_id, row in candidates.items():
        if row is not None and row.is_subagent:
            continue
        found.append(
            AgentSessionFacts(
                tool=TOOL,
                native_id=native_id,
                cwd=row.workspaces[0] if row is not None and row.workspaces else "",
                running_state=running_state(native_id, root, rows),
            )
        )
    return found


def _top_level_ids(in_scope: Callable[[str], bool], root: Path | None) -> list[str] | None:
    """Top-level, not-killed conversations with a workspace in scope, newest first; None if unreadable."""
    rows = read_summaries(root)
    if rows is None:
        return None
    mine = [
        r for r in rows.values()
        if not r.is_subagent and not r.killed and any(in_scope(w) for w in r.workspaces)
    ]
    mine.sort(key=lambda r: r.last_modified, reverse=True)
    return [r.id for r in mine]


def listed_native_ids(cwd: str, root: Path | None = None) -> list[str] | None:
    """Conversations whose workspace is `cwd` itself."""
    target = str(Path(cwd).resolve())
    return _top_level_ids(lambda w: str(Path(w).resolve()) == target, root)


def worktree_native_ids(in_worktree: Callable[[str], bool], root: Path | None = None) -> list[str] | None:
    """Conversations whose workspace is any directory of the worktree; None if unreadable."""
    return _top_level_ids(in_worktree, root)


def stop_session(native_id: str) -> StopResult:
    return StopResult(stopped=False, detail="no_stop_primitive")


def resume_argv(native_id: str) -> tuple[str, ...]:
    return ("agy", "--conversation", native_id)


def resume_command(native_id: str) -> str:
    return " ".join(resume_argv(native_id))
