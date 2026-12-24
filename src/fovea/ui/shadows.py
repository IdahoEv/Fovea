"""Session records that get no row of their own, because another row already stands for that conversation."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from fovea.record.query import HostState, takes_over
from fovea.ui import tags as tag_rules

LINK_FIELDS = ("workstream_id", "role", "purpose", "purpose_source")


@dataclass(frozen=True)
class Shadows:
    """What the agents themselves say about their sessions, by Fovea session ID."""

    subagents: frozenset[str] = frozenset()
    # Workers an agent warms ahead of time; nobody is using one yet.
    spares: frozenset[str] = frozenset()
    # A parked session -> the background job that carries its conversation on.
    parked: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Collapsed:
    host: HostState
    # A hidden session -> the session whose row shows its link or alerts.
    replaced: Mapping[str, str]

    def row_of(self, sid: str) -> str:
        while sid in self.replaced:
            sid = self.replaced[sid]
        return sid

    def standing_for(self, sids: Collection[str]) -> set[str]:
        """`sids` and every hidden session their rows stand for."""
        return set(sids) | {hidden for hidden in self.replaced if self.row_of(hidden) in sids}


def resolve(host: HostState, shadows: Shadows) -> Collapsed:
    """A view of `host`, never written back. A hidden session's open alerts move to the row that replaces it."""
    sessions = {str(s.get("id", "")): dict(s) for s in host.sessions}
    replaced: dict[str, str] = {}
    _merge_parked(sessions, shadows.parked, replaced)
    for sid, session in list(sessions.items()):
        if sid in shadows.spares and not session.get("workstream_id") and not tag_rules.open_attention(session):
            del sessions[sid]
        elif _is_subagent(session, sid, shadows):
            _drop_subagent(sessions, sid, replaced)
    return Collapsed(replace(host, sessions=tuple(sessions.values())), replaced)


def _is_subagent(session: Mapping[str, Any], sid: str, shadows: Shadows) -> bool:
    """A workstream's lead row is the workstream's own, however that session was started."""
    if session.get("role") == "lead" and session.get("workstream_id"):
        return False
    return bool(session.get("parent_id")) or sid in shadows.subagents


def _merge_parked(
    sessions: dict[str, dict[str, Any]], parked: Mapping[str, str], replaced: dict[str, str]
) -> None:
    for parent_id, child_id in parked.items():
        parent, child = sessions.get(parent_id), sessions.get(child_id)
        if parent is None or child is None:
            continue
        if takes_over(child, parent_id):
            child.update({k: parent[k] for k in LINK_FIELDS if parent.get(k)})
        _add_alerts(child, parent)
        replaced[parent_id] = child_id
        del sessions[parent_id]


def _drop_subagent(sessions: dict[str, dict[str, Any]], sid: str, replaced: dict[str, str]) -> None:
    """One with an open alert stays unless a lead's or its parent's row can show the alert instead."""
    session = sessions[sid]
    if tag_rules.open_attention(session):
        shown = _lead_for(sessions, session, sid) or _parent_of(sessions, session, replaced)
        if shown is None:
            return
        _add_alerts(shown, session)
        replaced[sid] = str(shown.get("id", ""))
    del sessions[sid]


def _lead_for(sessions: Mapping[str, dict[str, Any]], session: Mapping[str, Any], sid: str) -> dict[str, Any] | None:
    workstream = session.get("workstream_id")
    return next(
        (
            s for other, s in sessions.items()
            if workstream and other != sid and s.get("workstream_id") == workstream and s.get("role") == "lead"
        ),
        None,
    )


def _parent_of(
    sessions: Mapping[str, dict[str, Any]], session: Mapping[str, Any], replaced: Mapping[str, str]
) -> dict[str, Any] | None:
    parent = str(session.get("parent_id") or "")
    while parent in replaced:
        parent = replaced[parent]
    return sessions.get(parent)


def _add_alerts(target: dict[str, Any], source: Mapping[str, Any]) -> None:
    found = tag_rules.open_attention(dict(source))
    if found:
        target["attention"] = [*target.get("attention", []), *found]
