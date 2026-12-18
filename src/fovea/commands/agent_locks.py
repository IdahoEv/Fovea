"""Which processes hold agents' session locks, found once per command for every agent that uses them."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from fovea.adapters.agent import agy, codex


class AgentLocks:
    """Create one per command. The first question asks the OS about every held lock, because each
    separate lookup takes as long as one that covers them all."""

    def __init__(self, sessions: Iterable[Mapping[str, Any]] = ()) -> None:
        self._agy_ids = [
            str(s.get("native_id", "")) for s in sessions if s.get("tool") == agy.TOOL and s.get("state") == "open"
        ]
        self._codex: dict[str, codex.Liveness] | None = None
        self._holders: dict[Path, list[int]] | None = None
        self._asked: set[Path] = set()

    def codex(self) -> dict[str, codex.Liveness]:
        if self._codex is None:
            self._codex = codex.liveness_map(codex.config_dir(), finder=self._find)
        return self._codex

    def agy_pids(self, native_id: str) -> frozenset[int] | None:
        """None when no live process holds the conversation."""
        path = agy.held_lock(native_id)
        return None if path is None else frozenset(self._find([path])[path])

    def _find(self, paths: Iterable[Path]) -> dict[Path, list[int]]:
        wanted = list(paths)
        if self._holders is None:
            agy_locks = [p for native in self._agy_ids if (p := agy.held_lock(native)) is not None]
            every = {*wanted, *codex.held_locks(codex.config_dir()), *agy_locks}
            self._holders = codex.holder_pids_many(sorted(every)) or {}
            self._asked = every
        elif unseen := [p for p in wanted if p not in self._asked]:
            self._holders.update(codex.holder_pids_many(unseen) or {})
            self._asked.update(unseen)
        return {path: self._holders.get(path, []) for path in wanted}
