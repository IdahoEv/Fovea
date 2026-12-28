"""Pure traversal of a cycle definition: the pending steps, given what has been completed.

A step id is its path: `3`, `4.r2.1` (loop round 2), `2.t1.1` (first ticket)."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Any

REVIEW_LOOP = "review-loop"


@dataclass(frozen=True)
class Step:
    id: str
    kind: str
    arg: Any = None
    after: str = ""
    last: bool = False
    loop: str = ""
    round: int = 0
    max_rounds: int = 0
    ticket: int = 0
    ticket_prefix: str = ""
    defers: bool = False


@dataclass(frozen=True)
class _Progress:
    done: Collection[str]
    exited: Collection[str]
    ask: Collection[str]
    tickets: int


def pending(
    steps: list[Any],
    done: Collection[str],
    *,
    exited: Collection[str] = (),
    ask: Collection[str] = (),
    tickets: int = 1,
) -> list[Step]:
    """The steps to do now: one, or every unfinished member of a `parallel` block."""
    found = _walk_list(steps, "", Step(id="", kind=""), _Progress(done, exited, ask, max(tickets, 1)))
    return [replace(s, last=s.id == str(len(steps))) for s in found]


def _split(item: Any) -> tuple[str, Any]:
    if isinstance(item, str):
        return item, None
    key, value = next(iter(item.items()))
    return str(key), value


def _walk_list(items: list[Any], prefix: str, frame: Step, progress: _Progress) -> list[Step]:
    after = frame.after
    for index, item in enumerate(items, start=1):
        found = _walk(item, f"{prefix}{index}", replace(frame, after=after), progress)
        if found:
            return found
        after = _split(item)[0]
    return []


def _walk(item: Any, step_id: str, frame: Step, progress: _Progress) -> list[Step]:
    key, value = _split(item)
    if key == "parallel":
        return [
            s
            for index, member in enumerate(value, start=1)
            for s in _walk(member, f"{step_id}.{index}", frame, progress)
        ]
    if key == "per_ticket":
        for number in range(1, progress.tickets + 1):
            inner = replace(frame, ticket=number, ticket_prefix=f"{step_id}.t{number}.")
            if found := _walk_list(value, inner.ticket_prefix, inner, progress):
                return found
        return []
    if key == "loop":
        return _walk_loop(value, step_id, frame, progress)
    return [] if step_id in progress.done else [replace(frame, id=step_id, kind=key, arg=value)]


def _walk_loop(value: dict[str, Any], step_id: str, frame: Step, progress: _Progress) -> list[Step]:
    if step_id in progress.exited:
        return []
    max_rounds = int(value["max_rounds"])
    defers = any(k == "repair" and v["else"] == "defer" for k, v in map(_split, value["steps"]))
    standard = _standard_review(value["steps"])
    if standard is not None:
        if step_id not in progress.done:
            arg = {"review": standard[0], "max_rounds": max_rounds, **standard[1]}
            # Its own loop, so a findings question can follow it.
            return [replace(frame, id=step_id, kind=REVIEW_LOOP, arg=arg, defers=defers)]
    else:
        for number in range(1, max_rounds + 1):
            inner = replace(frame, loop=step_id, round=number, max_rounds=max_rounds, defers=defers)
            if found := _walk_list(value["steps"], f"{step_id}.r{number}.", inner, progress):
                return found
    ask_id = f"{step_id}.ask"
    if step_id in progress.ask and ask_id not in progress.done:
        return [replace(frame, id=ask_id, kind="stop", arg="findings", loop="")]
    return []


def _standard_review(steps: list[Any]) -> tuple[str, dict[str, str]] | None:
    """The review name and repair rule of a plain review, triage, repair loop body."""
    keys = [_split(s)[0] for s in steps]
    if keys != ["review", "triage", "repair"]:
        return None
    return str(steps[0]["review"]), dict(steps[2]["repair"])


def _reviews_in(item: Any) -> list[str]:
    key, value = _split(item)
    if key == "review":
        return [str(value)]
    if key in ("parallel", "per_ticket"):
        return [name for member in value for name in _reviews_in(member)]
    if key == "loop":
        return [name for member in value["steps"] for name in _reviews_in(member)]
    return []


def prune(steps: list[Any], disabled: Collection[str]) -> list[Any]:
    """Remove disabled reviews, and the loops and blocks that leaves with nothing to do."""
    kept: list[Any] = []
    for item in steps:
        key, value = _split(item)
        if key == "review" and str(value) in disabled:
            continue
        if key in ("parallel", "per_ticket"):
            inner = prune(value, disabled)
            if not inner:
                continue
            item = {key: inner}
        elif key == "loop":
            inner = prune(value["steps"], disabled)
            item = {key: {**value, "steps": inner}}
            lost_every_review = _reviews_in({key: value}) and not _reviews_in(item)
            if lost_every_review and all(_split(s)[0] in ("triage", "repair") for s in inner):
                continue
        kept.append(item)
    return kept


def drop_ticket_reviews(steps: list[Any]) -> list[Any]:
    """For a single ticket, whose own review would only repeat the whole-branch one."""
    kept: list[Any] = []
    for item in steps:
        key, value = _split(item)
        if key == "per_ticket":
            item = {key: [s for s in value if not _reviews_in(s)]}
        kept.append(item)
    return kept
