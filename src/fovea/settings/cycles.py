"""Validation and inspection helpers for declarative ticket cycles (ADR-0017)."""

from __future__ import annotations

import re
from typing import Any

BARE_STEPS = frozenset({"plan", "build", "open-pr", "stop", "triage"})
NON_PARALLEL_STEPS = frozenset({"build", "open-pr", "repair"})
REPAIR_AUTO_LEVELS = ("all", "major", "critical", "none")
REPAIR_ELSE_ACTIONS = ("ask", "defer")
MAX_CYCLE_DEPTH = 16
CYCLE_NAMES = ("default", "chain", "unattended")
CYCLE_KEYS = tuple(f"cycles.{name}" for name in CYCLE_NAMES)
CYCLE_KEY_RE = re.compile(r"\Acycles\.(?:" + "|".join(CYCLE_NAMES) + r")\Z")
_REVIEW_NAME_RE = re.compile(r"\A[A-Za-z0-9_-]+\Z")


def is_cycle_key(key: str) -> bool:
    return CYCLE_KEY_RE.fullmatch(key) is not None


def validate_cycle(value: Any, *, allow_custom: bool = False) -> str | None:
    """Return an error message if value is not a valid cycle definition, else None."""
    return _validate_step_list(value, "cycle", allow_custom=allow_custom, in_parallel=False, depth=0)


def _validate_step_list(
    value: Any,
    location: str,
    *,
    allow_custom: bool,
    in_parallel: bool,
    depth: int,
) -> str | None:
    if depth > MAX_CYCLE_DEPTH:
        return f"{location} exceeds maximum nesting depth of {MAX_CYCLE_DEPTH}"
    if not isinstance(value, list) or not value:
        return f"{location} must be a non-empty list of steps"
    for idx, item in enumerate(value):
        err = _validate_step(
            item,
            f"{location}[{idx}]",
            allow_custom=allow_custom,
            in_parallel=in_parallel,
            depth=depth,
        )
        if err is not None:
            return err
    return None


def _validate_step(
    item: Any,
    location: str,
    *,
    allow_custom: bool,
    in_parallel: bool,
    depth: int,
) -> str | None:
    if isinstance(item, str):
        if item not in BARE_STEPS:
            allowed = ", ".join(sorted(BARE_STEPS))
            return f"unknown step {item!r} at {location} (allowed: {allowed})"
        if in_parallel and item in NON_PARALLEL_STEPS:
            return f"step {item!r} is not allowed inside parallel at {location}"
        return None

    if not isinstance(item, dict) or len(item) != 1:
        return f"{location} must be a step name or single-key mapping"

    key, val = next(iter(item.items()))
    if not isinstance(key, str):
        return f"step key at {location} must be a string"

    if key == "review":
        if not isinstance(val, str) or not _REVIEW_NAME_RE.fullmatch(val):
            return f"review name at {location} must match [A-Za-z0-9_-]+, got {val!r}"
        return None

    if key == "repair":
        if in_parallel:
            return f"step 'repair' is not allowed inside parallel at {location}"
        return _validate_repair(val, f"{location}.repair")

    if key in ("run", "prompt"):
        if not allow_custom:
            return f"custom step {key!r} at {location} is only allowed in layers U and P"
        if not isinstance(val, str) or not val.strip():
            return f"{key} step at {location} must be a non-empty string"
        return None

    if key == "parallel":
        return _validate_step_list(
            val,
            f"{location}.parallel",
            allow_custom=allow_custom,
            in_parallel=True,
            depth=depth + 1,
        )

    if key == "loop":
        return _validate_loop(
            val,
            f"{location}.loop",
            allow_custom=allow_custom,
            in_parallel=in_parallel,
            depth=depth + 1,
        )

    if key == "per_ticket":
        return _validate_step_list(
            val,
            f"{location}.per_ticket",
            allow_custom=allow_custom,
            in_parallel=in_parallel,
            depth=depth + 1,
        )

    return f"unknown step mapping {key!r} at {location}"


def _validate_repair(val: Any, location: str) -> str | None:
    if not isinstance(val, dict):
        return f"{location} must be a mapping with keys auto and else"
    keys = set(val.keys())
    if keys != {"auto", "else"}:
        return f"{location} must have exactly keys auto and else"
    auto = val["auto"]
    if not isinstance(auto, str) or auto not in REPAIR_AUTO_LEVELS:
        allowed = ", ".join(REPAIR_AUTO_LEVELS)
        return f"{location}.auto must be one of [{allowed}], got {auto!r}"
    else_action = val["else"]
    if not isinstance(else_action, str) or else_action not in REPAIR_ELSE_ACTIONS:
        allowed = ", ".join(REPAIR_ELSE_ACTIONS)
        return f"{location}.else must be one of [{allowed}], got {else_action!r}"
    return None


def _validate_loop(
    val: Any,
    location: str,
    *,
    allow_custom: bool,
    in_parallel: bool,
    depth: int,
) -> str | None:
    if not isinstance(val, dict):
        return f"{location} must be a mapping with keys max_rounds and steps"
    keys = set(val.keys())
    if keys != {"max_rounds", "steps"}:
        return f"{location} must have exactly keys max_rounds and steps"
    max_rounds = val["max_rounds"]
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds < 1:
        return f"{location}.max_rounds must be an integer >= 1, got {max_rounds!r}"
    return _validate_step_list(
        val["steps"],
        f"{location}.steps",
        allow_custom=allow_custom,
        in_parallel=in_parallel,
        depth=depth,
    )


def extract_review_names(cycle: Any) -> set[str]:
    """Return every review name referenced by review: <name> steps in a cycle."""
    names: set[str] = set()
    _collect_reviews(cycle, names, depth=0)
    return names


def _collect_reviews(node: Any, names: set[str], depth: int) -> None:
    if depth > MAX_CYCLE_DEPTH or not isinstance(node, list):
        return
    for item in node:
        if not isinstance(item, dict) or len(item) != 1:
            continue
        key, val = next(iter(item.items()))
        if key == "review" and isinstance(val, str):
            names.add(val)
        elif key in ("parallel", "per_ticket"):
            _collect_reviews(val, names, depth + 1)
        elif key == "loop" and isinstance(val, dict):
            _collect_reviews(val.get("steps"), names, depth + 1)
