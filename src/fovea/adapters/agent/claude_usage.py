"""When Claude last answered and how long its last turn took, from the session transcript."""

from __future__ import annotations

from fovea.adapters.agent import tail, values


def turn_times(transcript_path: str) -> tuple[float | None, float | None]:
    """(last output, last completed turn's seconds)."""
    last_output: float | None = None
    turn: float | None = None
    for entry in tail.newest_first(transcript_path):
        if entry.get("isSidechain"):
            continue
        if last_output is None and entry.get("type") == "assistant":
            last_output = tail.epoch(entry.get("timestamp"))
        if turn is None and entry.get("subtype") == "turn_duration":
            millis = values.number(entry.get("durationMs"))
            turn = None if millis is None else millis / 1000
        if last_output is not None and turn is not None:
            break
    return last_output, turn
