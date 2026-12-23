"""The newest entries of an agent's JSON Lines transcript, read without loading all of it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

# The statusline runs every few seconds and transcripts grow to many megabytes.
TAIL_BYTES = 1 << 20


def newest_first(path: str | Path) -> Iterator[dict[str, Any]]:
    """Nothing when the file can't be read; lines that aren't JSON objects are skipped."""
    if not str(path):
        return
    try:
        with Path(path).open("rb") as file:
            file.seek(max(0, file.seek(0, 2) - TAIL_BYTES))
            lines = file.read().splitlines()
    except (OSError, ValueError):
        return
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


def epoch(stamp: Any) -> float | None:
    """Seconds since the epoch for an ISO 8601 string."""
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return None
