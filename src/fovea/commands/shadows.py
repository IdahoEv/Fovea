"""Ask each agent which of its session records are not a row of their own."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from fovea.adapters.agent import agy, claude, codex
from fovea.lifecycle import session as session_lc
from fovea.record.query import HostState
from fovea.ui import shadows as rules


def _of(sessions: Sequence[Mapping[str, Any]], tool: str) -> list[Mapping[str, Any]]:
    return [s for s in sessions if s.get("tool") == tool]


def _agy_subagents(sessions: Sequence[Mapping[str, Any]]) -> set[str]:
    mine = _of(sessions, agy.TOOL)
    rows = (agy.read_summaries() or {}) if mine else {}
    return {
        str(s.get("id", "")) for s in mine
        if (row := rows.get(str(s.get("native_id", "")))) is not None and row.is_subagent
    }


def _codex_subagents(sessions: Sequence[Mapping[str, Any]]) -> set[str]:
    return {
        str(s.get("id", "")) for s in _of(sessions, codex.TOOL)
        if codex.rollout_parent(str(s.get("transcript_path", "")))
    }


def find(sessions: Sequence[Mapping[str, Any]]) -> rules.Shadows:
    """OpenCode needs nothing here: its subagents are recorded with their parent."""
    files = claude.process_files() if _of(sessions, claude.TOOL) else []

    def sid(native: object) -> str:
        return session_lc.session_id_of(claude.TOOL, str(native))

    return rules.Shadows(
        subagents=frozenset(_agy_subagents(sessions) | _codex_subagents(sessions)),
        spares=frozenset(sid(n) for n in claude.spare_native_ids(files)),
        parked={sid(parent): sid(job["sessionId"]) for parent, job in claude.parked_sessions(files).items()},
    )


def resolve(host: HostState, *, tools: Collection[str] = ()) -> rules.Collapsed:
    """`host` as the views list it. With `tools`, only those agents are asked."""
    asked = [s for s in host.sessions if not tools or s.get("tool") in tools]
    return rules.resolve(host, find(asked))


def current(host: HostState, *, tools: Collection[str] = ()) -> HostState:
    return resolve(host, tools=tools).host
