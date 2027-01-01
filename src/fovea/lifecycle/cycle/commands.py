"""Pure planning for manual review commands on a declared ticket cycle (ADR-0017)."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any

from fovea.lifecycle.cycle import engine


@dataclass(frozen=True)
class CommandSpec:
    name: str
    scope: str  # "all" | "local" | "github" | "comments"
    single_round: bool
    supports_unattended: bool


REVIEW_COMMANDS: dict[str, CommandSpec] = {
    "review-cycle": CommandSpec("review-cycle", "all", single_round=False, supports_unattended=True),
    "review-round": CommandSpec("review-round", "all", single_round=True, supports_unattended=False),
    "local-review-cycle": CommandSpec("local-review-cycle", "local", single_round=False, supports_unattended=True),
    "local-review-round": CommandSpec("local-review-round", "local", single_round=True, supports_unattended=False),
    "github-review-cycle": CommandSpec("github-review-cycle", "github", single_round=False, supports_unattended=True),
    "github-review-round": CommandSpec("github-review-round", "github", single_round=True, supports_unattended=False),
    "github-review-comments": CommandSpec(
        "github-review-comments", "comments", single_round=True, supports_unattended=False
    ),
}

DEFAULT_REPAIR: dict[str, str] = {"auto": "all", "else": "ask"}
_REVIEW_KINDS = frozenset({"review", "triage", "repair"})


@dataclass(frozen=True)
class ReviewLoop:
    reviews: tuple[str, ...]
    max_rounds: int
    repair: dict[str, str]
    has_stop: bool = False


@dataclass(frozen=True)
class PlanSegment:
    reviews: tuple[str, ...]
    start_round: int
    run_rounds: int
    declared_max_rounds: int
    repair: dict[str, str]
    has_stop: bool


@dataclass(frozen=True)
class CommandPlan:
    spec: CommandSpec
    matches_position: bool
    pending_steps: tuple[engine.Step, ...]
    segments: tuple[PlanSegment, ...]
    unattended: bool
    mode: str
    narrow: bool


def _split(item: Any) -> tuple[str, Any]:
    if isinstance(item, str):
        return item, None
    key, value = next(iter(item.items()))
    return str(key), value


def _reviews_in(item: Any) -> list[str]:
    key, value = _split(item)
    if key == "review":
        return [str(value)]
    if key in ("parallel", "per_ticket"):
        return [name for member in value for name in _reviews_in(member)]
    if key == "loop":
        return [name for member in value["steps"] for name in _reviews_in(member)]
    return []


def _loop_repair(steps: list[Any]) -> dict[str, str]:
    for item in steps:
        key, value = _split(item)
        if key == "repair" and isinstance(value, dict):
            return {"auto": str(value["auto"]), "else": str(value["else"])}
    return dict(DEFAULT_REPAIR)


def _loop_has_stop(steps: list[Any]) -> bool:
    for item in steps:
        key, value = _split(item)
        if key == "stop":
            return True
        if key in ("parallel", "per_ticket") and _loop_has_stop(value):
            return True
        if key == "loop" and _loop_has_stop(value["steps"]):
            return True
    return False


def _collect_loops(steps: list[Any], *, include_per_ticket: bool) -> list[ReviewLoop]:
    loops: list[ReviewLoop] = []
    bare_reviews: list[str] = []
    for item in steps:
        key, value = _split(item)
        if key == "loop":
            bare_reviews.clear()
            found = tuple(dict.fromkeys(_reviews_in(item)))
            if found:
                loops.append(
                    ReviewLoop(
                        reviews=found,
                        max_rounds=int(value["max_rounds"]),
                        repair=_loop_repair(value["steps"]),
                        has_stop=_loop_has_stop(value["steps"]),
                    )
                )
        elif key == "per_ticket":
            bare_reviews.clear()
            if include_per_ticket:
                loops.extend(_collect_loops(value, include_per_ticket=True))
        elif key in ("review", "parallel"):
            bare_reviews.extend(_reviews_in(item))
        elif key == "repair" and bare_reviews:
            loops.append(
                ReviewLoop(
                    reviews=tuple(dict.fromkeys(bare_reviews)),
                    max_rounds=1,
                    repair={"auto": str(value["auto"]), "else": str(value["else"])},
                )
            )
            bare_reviews.clear()
        elif key not in ("triage",):
            if bare_reviews:
                loops.append(
                    ReviewLoop(
                        reviews=tuple(dict.fromkeys(bare_reviews)),
                        max_rounds=1,
                        repair=dict(DEFAULT_REPAIR),
                    )
                )
                bare_reviews.clear()
    if bare_reviews:
        loops.append(
            ReviewLoop(
                reviews=tuple(dict.fromkeys(bare_reviews)),
                max_rounds=1,
                repair=dict(DEFAULT_REPAIR),
            )
        )
    return loops


def extract_loops(
    cycle_steps: list[Any],
    source_of: Callable[[str], str],
    scope: str,
    *,
    fallback_reviews: tuple[str, ...] = (),
) -> list[ReviewLoop]:
    """Return the declared review loops filtered to `scope`."""
    raw = _collect_loops(cycle_steps, include_per_ticket=False)
    if not raw:
        raw = _collect_loops(cycle_steps, include_per_ticket=True)

    if scope == "comments":
        gh_loops = [
            loop
            for loop in raw
            if any(source_of(name) == "github" for name in loop.reviews)
        ]
        reviews = tuple(
            dict.fromkeys(
                name
                for loop in gh_loops
                for name in loop.reviews
                if source_of(name) == "github"
            )
        ) or fallback_reviews
        repair = gh_loops[0].repair if gh_loops else dict(DEFAULT_REPAIR)
        return [ReviewLoop(reviews=reviews, max_rounds=1, repair=repair)] if reviews else []

    filtered: list[ReviewLoop] = []
    for loop in raw:
        if scope == "all":
            kept = loop.reviews
        else:
            kept = tuple(name for name in loop.reviews if source_of(name) == scope)
        if kept:
            filtered.append(
                ReviewLoop(
                    reviews=kept,
                    max_rounds=loop.max_rounds,
                    repair=dict(loop.repair),
                    has_stop=loop.has_stop,
                )
            )
    if not filtered and fallback_reviews:
        filtered.append(
            ReviewLoop(reviews=fallback_reviews, max_rounds=3, repair=dict(DEFAULT_REPAIR))
        )
    return filtered


def _step_sources(step: engine.Step, source_of: Callable[[str], str]) -> set[str]:
    if step.loop and step.reviews:
        return {source_of(name) for name in step.reviews}
    if step.kind == "review":
        return {source_of(str(step.arg))}
    return {source_of(name) for name in step.reviews}


def match_position(
    pending: Collection[engine.Step],
    spec: CommandSpec,
    source_of: Callable[[str], str],
) -> bool:
    """True only when `spec` matches the current pending cycle step(s)."""
    steps = list(pending)
    if not steps:
        return False
    if spec.scope == "comments":
        if not all(s.kind in ("triage", "repair") for s in steps):
            return False
        sources = {src for s in steps for src in _step_sources(s, source_of)}
        return sources == {"github"}
    if not all(s.kind in _REVIEW_KINDS for s in steps):
        return False
    sources = {src for s in steps for src in _step_sources(s, source_of)}
    if not sources:
        return False
    if spec.scope == "all":
        return True
    return sources == {spec.scope}


def recorded_rounds(record: Mapping[str, Any] | None, sources: Collection[str]) -> int:
    """Highest round recorded on the workstream for any source in `sources`."""
    if not record or not sources:
        return 0
    return max(
        (
            int(entry.get("round", 0))
            for entry in record.get("reviews", [])
            if isinstance(entry, Mapping) and str(entry.get("source", "")) in sources
        ),
        default=0,
    )


def plan_command(
    spec: CommandSpec,
    cycle_steps: list[Any],
    *,
    pending: list[engine.Step],
    record: Mapping[str, Any] | None,
    source_of: Callable[[str], str],
    fallback_reviews: tuple[str, ...] = (),
    rounds_override: int | None = None,
    unattended: bool = False,
    mode: str = "default",
    narrow: bool = False,
) -> CommandPlan:
    """Compute whether a manual review command moves cycle position and how many rounds to run."""
    effective_unattended = unattended and spec.supports_unattended
    matches = match_position(pending, spec, source_of)
    loops = extract_loops(cycle_steps, source_of, spec.scope, fallback_reviews=fallback_reviews)
    segments: list[PlanSegment] = []
    for loop in loops:
        loop_sources = {source_of(name) for name in loop.reviews}
        prior = recorded_rounds(record, loop_sources)
        if spec.single_round:
            run_rounds = 1
        elif rounds_override is not None:
            run_rounds = max(1, rounds_override)
        else:
            run_rounds = max(1, loop.max_rounds - prior)
        repair = (
            {"auto": loop.repair["auto"], "else": "defer"}
            if effective_unattended
            else dict(loop.repair)
        )
        segments.append(
            PlanSegment(
                reviews=loop.reviews,
                start_round=prior + 1,
                run_rounds=run_rounds,
                declared_max_rounds=loop.max_rounds,
                repair=repair,
                has_stop=False if effective_unattended else loop.has_stop,
            )
        )
    return CommandPlan(
        spec=spec,
        matches_position=matches,
        pending_steps=tuple(pending),
        segments=tuple(segments),
        unattended=effective_unattended,
        mode=mode,
        narrow=narrow,
    )
