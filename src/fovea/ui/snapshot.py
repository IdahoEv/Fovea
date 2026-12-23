"""`fovea snapshot --host-json`: this host's records and running checks for a cross-host collector (B10)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fovea.record.query import HostState

SCHEMA_VERSION = 0


def host_snapshot(
    host: HostState,
    *,
    host_id: str,
    read_at: str,
    running: Mapping[str, str],
    readings: Mapping[str, Any] | None = None,
    unlinked_worktrees: list[dict[str, Any]] | None = None,
    projects: Mapping[str, str] | None = None,
    herdr_core_id: str = "",
    joins: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        **({"herdr_core_id": herdr_core_id} if herdr_core_id else {}),
        "schema_version": SCHEMA_VERSION,
        "host_id": host_id,
        "read_at": read_at,
        "sessions": list(host.sessions),
        "running_checks": [
            {"session_id": str(s.get("id", "")), "state": running.get(str(s.get("id", "")), "unknown")}
            for s in host.sessions
        ],
        "workstreams": [
            {"id": w.id, "path": w.path, "status": w.status, "reason": w.reason, "record": w.record}
            | ({"cleanup": w.cleanup} if w.cleanup else {})
            | ({"repo": w.repo} if w.repo else {})
            | ({"common_dir": w.common_dir} if w.common_dir else {})
            for w in host.workstreams
        ],
        "readings": dict(readings or {}),
        "unlinked_worktrees": list(unlinked_worktrees or []),
        "projects": {k: v for k, v in (projects or {}).items() if v},
        "joins": list(joins or []),
    }
