"""The review-rounds status line: `2 local*, 1 <Bot label>`, where `*` marks a round in flight."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Protocol


class Provider(Protocol):
    @property
    def label(self) -> str: ...
    @property
    def author_pattern(self) -> str: ...
    @property
    def unavailable_patterns(self) -> tuple[str, ...]: ...
    @property
    def in_flight(self) -> str: ...


def local_rounds(events: Sequence[Mapping[str, Any]]) -> str:
    """Highest local round started, starred while the latest local event is a round start."""
    # Time first: `seq` only orders the events of one host.
    local = sorted(
        (e for e in events if e.get("source") == "local"),
        key=lambda e: (str(e.get("time") or ""), str(e.get("host_id") or ""), int(e.get("seq") or 0)),
    )
    started = [int(e.get("round") or 0) for e in local if e.get("change") == "round_started"]
    highest = max(started, default=0)
    if not highest:
        return "0"
    return f"{highest}*" if local[-1].get("change") == "round_started" else str(highest)


def _by(pattern: str, login: object) -> bool:
    return re.search(pattern, str(login or ""), re.IGNORECASE) is not None


def _unavailable(provider: Provider, review: Mapping[str, Any]) -> bool:
    return any(_by(pattern, review.get("body")) for pattern in provider.unavailable_patterns)


def _latest(reviews: Sequence[Mapping[str, Any]]) -> str:
    return max((str(r.get("submitted_at") or "") for r in reviews), default="")


def _requested_at(provider: Provider, timeline: Sequence[Mapping[str, Any]]) -> str:
    """When the bot's still-standing review request was made, or empty."""
    events = [e for e in timeline if _by(provider.author_pattern, (e.get("requestedReviewer") or {}).get("login"))]
    if not events or events[-1].get("__typename") != "ReviewRequestedEvent":
        return ""
    return str(events[-1].get("createdAt") or "")


def is_in_flight(
    provider: Provider,
    reviews: Sequence[Mapping[str, Any]],
    timeline: Sequence[Mapping[str, Any]],
    head_at: str,
) -> bool:
    """Whether `provider` already has a review pending for the current PR state."""
    authored = [r for r in reviews if _by(provider.author_pattern, (r.get("user") or {}).get("login"))]
    real = [r for r in authored if not _unavailable(provider, r)]
    if provider.in_flight == "request":
        # An unavailable notice answers a request without counting as a round.
        return _requested_at(provider, timeline) > _latest(authored)
    if provider.in_flight == "push":
        return bool(real) and head_at > _latest(real)
    return False


def _bot_part(
    provider: Provider,
    reviews: Sequence[Mapping[str, Any]],
    timeline: Sequence[Mapping[str, Any]],
    head_at: str,
) -> str:
    authored = [r for r in reviews if _by(provider.author_pattern, (r.get("user") or {}).get("login"))]
    real = [r for r in authored if not _unavailable(provider, r)]
    in_flight = is_in_flight(provider, reviews, timeline, head_at)
    if not real and not in_flight:
        return ""
    return f"{len(real)} {provider.label}{'*' if in_flight else ''}"


def bot_rounds(
    providers: Sequence[Provider],
    reviews: Sequence[Mapping[str, Any]],
    timeline: Sequence[Mapping[str, Any]],
    head_at: str,
) -> list[str]:
    return [part for p in providers if (part := _bot_part(p, reviews, timeline, head_at))]


def status_line(local: str, bots: Sequence[str], *, bare: bool) -> str:
    count, star = (local[:-1], "*") if local.endswith("*") else (local, "")
    parts = ", ".join([f"{count} local{star}", *bots])
    return parts if bare else f"Code Review Rounds: {parts}"
