"""What a parked workstream's row says."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Park:
    parked: bool = False
    reason: str = ""
    until: str = ""


def park_of(record: Mapping[str, Any]) -> Park:
    entry = record.get("park")
    if not isinstance(entry, Mapping):
        return Park()
    until = entry.get("until")
    blocker = f"#{until.get('id', '')}" if isinstance(until, Mapping) else ""
    return Park(True, str(entry.get("reason", "")), blocker)


def owes_cleanup(cleanup: object, causes: Iterable[object]) -> bool:
    """A cleanup still owed must stay visible, however the workstream was set aside."""
    return bool(cleanup) or "finish-failed" in causes


def park_note(reason: str, until: str) -> str:
    return "; ".join(p for p in (f"parked: {reason}" if reason else "parked", f"until {until}" if until else "") if p)
