"""Pure traversal of a cycle definition: the pending steps, given what has been completed.

A step id is its path: `3`, `4.r2.1` (loop round 2), `2.t1.1` (first ticket)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from typing import Any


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
    declared_max_rounds: int = 0
    ticket: int = 0
    ticket_prefix: str = ""
    defers: bool = False
    reviews: tuple[str, ...] = ()
    review_group: str = ""

    @property
    def group_id(self) -> str:
        return self.loop or self.review_group


@dataclass(frozen=True)
class _Progress:
    done: Collection[str]
    exited: Collection[str]
    ask: Collection[str]
    tickets: int
    unattended: bool
    round_offsets: Mapping[str, int]
    round_limits: Mapping[str, int]


def split_step(item: Any) -> tuple[str, Any]:
    if isinstance(item, str):
        return item, None
    key, value = next(iter(item.items()))
    return str(key), value


def reviews_in(item: Any) -> list[str]:
    key, value = split_step(item)
    if key == "review":
        return [str(value)]
    if key in ("parallel", "per_ticket"):
        return [name for member in value for name in reviews_in(member)]
    if key == "loop":
        return [name for member in value["steps"] for name in reviews_in(member)]
    return []


def has_review_after(steps: list[Any], step_id: str) -> bool:
    """True when any later step in the same container (or an enclosing one) contains a review."""
    tokens = step_id.split(".")

    def _walk(items: list[Any], pos: int) -> bool:
        if pos >= len(tokens) or not tokens[pos].isdigit():
            return False
        idx = int(tokens[pos])
        if idx < 1 or idx > len(items):
            return False
        if any(reviews_in(item) for item in items[idx:]):
            return True
        if pos + 1 >= len(tokens):
            return False
        key, value = split_step(items[idx - 1])
        if key == "per_ticket" and tokens[pos + 1].startswith("t"):
            return _walk(value, pos + 2)
        if key == "loop" and tokens[pos + 1].startswith("r"):
            return _walk(value["steps"], pos + 2)
        if key == "parallel":
            return _walk(value, pos + 1)
        return False

    return _walk(steps, 0)


def loop_stops(steps: list[Any], loop_id: str, round_number: int) -> list[str]:
    """All `stop` step ids directly inside `loop_id` for `round_number`, in order."""
    tokens = loop_id.split(".")

    def _find_loop(items: list[Any], pos: int) -> list[Any] | None:
        if pos >= len(tokens) or not tokens[pos].isdigit():
            return None
        idx = int(tokens[pos])
        if idx < 1 or idx > len(items):
            return None
        key, value = split_step(items[idx - 1])
        if pos + 1 == len(tokens):
            return list(value["steps"]) if key == "loop" else None
        if key == "per_ticket" and tokens[pos + 1].startswith("t"):
            return _find_loop(value, pos + 2)
        if key == "loop" and tokens[pos + 1].startswith("r"):
            return _find_loop(value["steps"], pos + 2)
        if key == "parallel":
            return _find_loop(value, pos + 1)
        return None

    body = _find_loop(steps, 0)
    if not body:
        return []
    prefix = f"{loop_id}.r{round_number}."
    return [f"{prefix}{i}" for i, item in enumerate(body, start=1) if split_step(item)[0] == "stop"]


def pending(
    steps: list[Any],
    done: Collection[str],
    *,
    exited: Collection[str] = (),
    ask: Collection[str] = (),
    tickets: int = 1,
    unattended: bool = False,
    round_offsets: Mapping[str, int] | None = None,
    round_limits: Mapping[str, int] | None = None,
) -> list[Step]:
    """The steps to do now: one, or every unfinished member of a `parallel` block."""
    progress = _Progress(
        done=done,
        exited=exited,
        ask=ask,
        tickets=max(tickets, 1),
        unattended=unattended,
        round_offsets=round_offsets or {},
        round_limits=round_limits or {},
    )
    found = _walk_list(steps, "", Step(id="", kind=""), progress)
    return [replace(s, last=s.id == str(len(steps))) for s in found]


def _walk_list(items: list[Any], prefix: str, frame: Step, progress: _Progress) -> list[Step]:
    after = frame.after
    preceding: list[str] = []
    group_id = ""
    for index, item in enumerate(items, start=1):
        step_id = f"{prefix}{index}"
        key, _value = split_step(item)
        item_frame = replace(frame, after=after)
        if not frame.loop:
            if key in ("review", "parallel"):
                item_reviews = reviews_in(item)
                if item_reviews:
                    if not preceding:
                        group_id = step_id
                    preceding.extend(item_reviews)
                    item_frame = replace(
                        item_frame,
                        reviews=tuple(dict.fromkeys(preceding)),
                        review_group=group_id,
                    )
            elif key in ("triage", "repair"):
                if preceding:
                    item_frame = replace(
                        item_frame,
                        reviews=tuple(dict.fromkeys(preceding)),
                        review_group=group_id,
                    )
            elif key != "stop":
                preceding.clear()
                group_id = ""
        found = _walk(item, step_id, item_frame, progress)
        if found:
            return found
        if not frame.loop and key == "repair":
            preceding.clear()
            group_id = ""
        after = key
    return []


def _walk(item: Any, step_id: str, frame: Step, progress: _Progress) -> list[Step]:
    key, value = split_step(item)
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
    if key == "stop" and frame.loop and progress.unattended:
        return []
    return [] if step_id in progress.done else [replace(frame, id=step_id, kind=key, arg=value)]


def _walk_loop(value: dict[str, Any], step_id: str, frame: Step, progress: _Progress) -> list[Step]:
    if step_id not in progress.exited:
        offset = max(0, int(progress.round_offsets.get(step_id, 0)))
        declared_max = int(value["max_rounds"])
        override_max = progress.round_limits.get(step_id)
        max_rounds = int(override_max) if override_max is not None else declared_max
        defers = progress.unattended or any(
            k == "repair" and v["else"] == "defer" for k, v in map(split_step, value["steps"])
        )
        reviews = tuple(dict.fromkeys(reviews_in({"loop": value})))
        for number in range(offset + 1, max_rounds + 1):
            inner = replace(
                frame,
                loop=step_id,
                round=number,
                max_rounds=max_rounds,
                declared_max_rounds=declared_max,
                defers=defers,
                reviews=reviews,
            )
            if found := _walk_list(value["steps"], f"{step_id}.r{number}.", inner, progress):
                return found
    ask_id = f"{step_id}.ask"
    if step_id in progress.ask and ask_id not in progress.done:
        return [replace(frame, id=ask_id, kind="stop", arg="findings", loop="")]
    return []


def prune(steps: list[Any], disabled: Collection[str]) -> list[Any]:
    """Remove disabled reviews, and the loops, blocks, and bare triage/repair steps left without one."""
    kept: list[Any] = []
    had_reviews = False
    kept_reviews = False
    for item in steps:
        key, value = split_step(item)
        if key == "review":
            had_reviews = True
            if str(value) in disabled:
                continue
            kept_reviews = True
            kept.append(item)
            continue
        if key == "parallel":
            orig_reviews = reviews_in(item)
            inner = prune(value, disabled)
            if orig_reviews:
                had_reviews = True
                if any(reviews_in(s) for s in inner):
                    kept_reviews = True
            if not inner:
                continue
            kept.append({key: inner})
            continue
        if key in ("triage", "repair"):
            if had_reviews and not kept_reviews:
                if key == "repair":
                    had_reviews = False
                    kept_reviews = False
                continue
            kept.append(item)
            if key == "repair":
                had_reviews = False
                kept_reviews = False
            continue
        if key == "stop" and had_reviews:
            # Keep non-loop stop between review/triage and repair; drop it only if the whole review group vanished.
            if kept_reviews:
                kept.append(item)
            continue
        had_reviews = False
        kept_reviews = False
        if key == "per_ticket":
            inner = prune(value, disabled)
            if not inner:
                continue
            item = {key: inner}
        elif key == "loop":
            inner = prune(value["steps"], disabled)
            item = {key: {**value, "steps": inner}}
            lost_every_review = reviews_in({key: value}) and not reviews_in(item)
            if lost_every_review and all(split_step(s)[0] in ("triage", "repair") for s in inner):
                continue
        kept.append(item)
    return kept


def drop_ticket_reviews(steps: list[Any]) -> list[Any]:
    """For a single ticket, whose own review would only repeat the whole-branch one."""
    kept: list[Any] = []
    for item in steps:
        key, value = split_step(item)
        if key == "per_ticket":
            without_loops = [s for s in value if not (split_step(s)[0] == "loop" and reviews_in(s))]
            ticket_reviews = {name for s in without_loops for name in reviews_in(s)}
            item = {key: prune(without_loops, ticket_reviews) if ticket_reviews else without_loops}
        kept.append(item)
    return kept


def snapshot_steps(values: Mapping[str, Any], *, ticket_count: int) -> tuple[str, list[Any]]:
    """Select and prune the active cycle from resolved settings."""
    if values.get("workflow.unattended") is True:
        name = "unattended"
    elif ticket_count > 1:
        name = "chain"
    else:
        name = "default"
    steps = values.get(f"cycles.{name}") or values.get("cycles.default")
    if not steps:
        raise ValueError(f"no cycles.{name} or cycles.default is configured")
    review_names = {r for item in steps for r in reviews_in(item)}
    disabled = {n for n in review_names if values.get(f"reviews.{n}.enabled") is False}
    pruned = prune(list(steps), disabled)
    if name == "unattended" and ticket_count < 2:
        pruned = drop_ticket_reviews(pruned)
    return name, pruned
