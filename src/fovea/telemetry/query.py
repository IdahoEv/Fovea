"""Read back the few logged events that commands render (review summaries for the PR body)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def events(log_dir: Path, event_type: str, *, workstream_id: str = "") -> list[dict[str, Any]]:
    """Matching events from every monthly log, in `seq` order; unreadable lines are skipped."""
    found: list[dict[str, Any]] = []
    if not log_dir.is_dir():
        return found
    for file in sorted(log_dir.glob("*.jsonl")):
        try:
            lines = file.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("type") != event_type:
                continue
            if workstream_id and event.get("workstream_id") != workstream_id:
                continue
            found.append(event)
    return sorted(found, key=lambda e: (str(e.get("host_id", "")), int(e.get("seq", 0) or 0)))


def review_summaries(log_dir: Path, workstream_id: str) -> list[dict[str, Any]]:
    return [e for e in events(log_dir, "review.state", workstream_id=workstream_id) if e.get("change") == "summary"]
