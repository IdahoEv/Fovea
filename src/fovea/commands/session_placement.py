"""Role-aware session placement shared by `/start`, `/discuss`, and `/iterate`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from fovea.commands import runtime
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv

PlacementAction = Literal["launch", "in_place", "ask"]


@dataclass(frozen=True)
class PlacementDecision:
    action: PlacementAction
    session_id: str = ""
    reason: str = ""


def decide_session_placement(
    args: runtime.SessionArgs,
    env: LifecycleEnv,
    *,
    force_launch: bool = False,
) -> PlacementDecision:
    """Return ``launch`` for roled callers, ``in_place`` for unroled callers, or ``ask`` when ambiguous."""
    if force_launch:
        explicit = str(getattr(args, "session", "") or "")
        return PlacementDecision(action="launch", session_id=explicit, reason="explicit launch requested")
    try:
        resolution = runtime.resolve_session(args, env)
    except session_lc.CallingSessionError as exc:
        return PlacementDecision(action="ask", reason=str(exc))
    record = resolution.record
    session_id = str(record.get("id", ""))
    role = record.get("role")
    if isinstance(role, str) and role.strip():
        return PlacementDecision(action="launch", session_id=session_id, reason=f"caller has role {role.strip()}")
    purpose = record.get("purpose")
    if isinstance(purpose, str) and purpose.strip():
        return PlacementDecision(action="launch", session_id=session_id, reason=f"caller has purpose {purpose.strip()}")
    if record.get("workstream_id"):
        return PlacementDecision(action="launch", session_id=session_id, reason="caller is linked to a workstream")
    return PlacementDecision(action="in_place", session_id=session_id, reason="caller has no role")
